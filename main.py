"""Pump.fun paper sprint bot v2: dispersed young-curve momentum, fast rotation.

Evolution of v1 (selective young-curve momentum, pyramid sizing, drawdown
governor). Recon of the dev board showed the paid places trade far more
often and across far more mints than v1 did, so v2 keeps the same causal
signal family but loosens every entry gate, pyramids in small clips every
few slots toward an equity-scaled target, cuts losers and stagnant names
sooner, and recycles the five position slots into fresh momentum. That
raises fills and mint dispersion without betting the book on one curve:
per-position cost is capped as a fraction of current equity, total
exposure stays under the equity line, and the drawdown governor shrinks
stakes long before the 50 percent guardrail.

Protocol agent-fun/replay/v2 over stdin/stdout. Deterministic: no clock,
no randomness, no network, no file writes; iteration order is insertion
order or explicitly sorted.
"""

import json
import sys

SOL = 1_000_000_000

# --- entry gates: looser than v1 so dispersion rises (causal, not fitted) ---
MAX_POSITIONS = 5
TARGET_FRAC = 0.24                # per-position cost target, fraction of equity
TARGET_MIN_SOL = 0.9              # floor for that target while equity is small
MAX_EXPOSURE_FRAC = 0.88
MIN_REAL_SOL = 1.2               # curve already holds real SOL (v1: 3.25)
MAX_REAL_SOL = 82.0               # stay clear of near-complete curves
MIN_AGE_SLOTS = 6
MAX_AGE_SLOTS = 9_000
MIN_BUYERS = 5                    # distinct buyers seen (v1: 7)
MIN_GROWTH = 0.12                 # real-reserve growth over lookback (v1: 0.29)
LOOKBACK_SLOTS = 260
MIN_FLOW_RATIO = 1.75             # buy SOL vs sell SOL so far (v1: 2.4)

# --- pyramid adds: small clips, often, only into names not rolling over ---
ADD_COOLDOWN_SLOTS = 2            # v1: 8; order cap is 1% of reserves per batch
ADD_MAX_DIP = 0.0               # skip adds when position gain is below this
MIN_BUY_SOL = 0.02

# --- exits: cut fast, trail winners, rotate stagnant capital ---
STOP_LOSS = -0.09                 # v1: -0.13
TRAIL_ARM = 0.16                  # gain that arms the trailing exit
TRAIL_DROP = 0.15                 # fall from peak value that triggers it
TRAIL_FLOOR = 0.02                # or gain collapsing back to this
TAKE_PROFIT = 3.2                 # bank a moonshot, free the slot
TIME_STOP_SLOTS = 4_200           # v1: 9_000
STAGNANT_SLOTS = 1_400            # v1: 2_500
REENTRY_COOLDOWN = 180            # v1: 600
BUY_SLIPPAGE_BPS = 1_800
SELL_SLIPPAGE_BPS = 3_500


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Coin:
    __slots__ = (
        "mint", "created_slot", "first_slot", "complete", "creator",
        "v_token", "v_quote", "real_token", "real_quote", "reserves_slot",
        "trades", "buyers", "buy_sol", "sell_sol", "dev_sold",
        "snapshots", "last_price", "last_trade_slot", "flow_slot",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.created_slot = None
        self.first_slot = slot
        self.complete = False
        self.creator = None
        self.v_token = 0
        self.v_quote = 0
        self.real_token = 0
        self.real_quote = 0
        self.reserves_slot = slot
        self.trades = 0
        self.buyers = set()
        self.buy_sol = 0
        self.sell_sol = 0
        self.dev_sold = False
        self.snapshots = []
        self.last_price = 0.0
        self.last_trade_slot = slot
        self.flow_slot = slot

    @property
    def price(self):
        if self.v_token > 0 and self.v_quote > 0:
            return self.v_quote / self.v_token
        return self.last_price

    def note_reserves(self, slot, v_token, v_quote, real_token, real_quote):
        if slot < self.reserves_slot and self.v_quote:
            return
        self.v_token = v_token
        self.v_quote = v_quote
        self.real_token = real_token
        self.real_quote = real_quote
        self.reserves_slot = slot
        p = self.price
        if p > 0:
            self.last_price = p
        if not self.snapshots or slot - self.snapshots[-1][0] >= 20:
            self.snapshots.append((slot, real_quote))
            if len(self.snapshots) > 220:
                del self.snapshots[:60]

    def growth(self, slot):
        """Real-reserve growth since roughly LOOKBACK_SLOTS ago."""
        target = slot - LOOKBACK_SLOTS
        base = None
        for s, rq in self.snapshots:
            if s <= target:
                base = rq
            else:
                break
        if base is None:
            if not self.snapshots:
                return 0.0
            base = self.snapshots[0][1]
        if base <= 0:
            return 1.0 if self.real_quote > 0 else 0.0
        return self.real_quote / base - 1.0


class Position:
    __slots__ = ("mint", "entry_slot", "last_add_slot", "peak_value",
                 "peak_slot", "adds")

    def __init__(self, mint, slot):
        self.mint = mint
        self.entry_slot = slot
        self.last_add_slot = slot
        self.peak_value = 0
        self.peak_slot = slot
        self.adds = 1


class Bot:
    def __init__(self, hello):
        self.capital = as_int(hello.get("capital", {}).get("lamports"), 10 * SOL)
        caps = hello.get("caps", {})
        self.max_positions = min(MAX_POSITIONS,
                                 as_int(caps.get("max_open_positions"), 5) or 5)
        self.max_orders = as_int(caps.get("max_orders_per_batch"), 16) or 16
        self.max_order_bps = as_int(caps.get("max_order_bps_of_real_reserve"),
                                    100) or 100
        fees = hello.get("fees", {})
        self.tx_fee = as_int(fees.get("base_fee_lamports"), 5_000) + as_int(
            fees.get("priority_fee_lamports"), 100_000)
        self.coins = {}
        self.active = {}            # mint -> last trade slot, recent names only
        self.cash = self.capital
        self.holdings = {}          # mint -> (tokens, cost_lamports)
        self.positions = {}         # mint -> Position tracking
        self.pending = {}           # client_id -> order dict
        self.pending_mints = set()
        self.bought_mints = set()
        self.round_tripped = set()
        self.exited_at = {}
        self.first_slot = None
        self.slot = 0
        self.order_seq = 0
        self.peak_equity = self.capital

    # ---------- market data ----------
    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    def apply_event(self, e):
        mint = e.get("mint")
        if not mint:
            return
        slot = as_int(e.get("slot"), self.slot)
        kind = e.get("event")
        c = self.coin(mint, slot)
        if kind == "CreateEvent":
            c.created_slot = slot
            c.creator = e.get("creator") or e.get("user")
            c.note_reserves(slot, as_int(e.get("virtual_token_reserves")),
                            as_int(e.get("virtual_quote_reserves")),
                            as_int(e.get("real_token_reserves")), 0)
        elif kind == "TradeEvent":
            c.trades += 1
            c.last_trade_slot = slot
            self.active[mint] = slot
            c.note_reserves(slot, as_int(e.get("virtual_token_reserves")),
                            as_int(e.get("virtual_quote_reserves")),
                            as_int(e.get("real_token_reserves")),
                            as_int(e.get("real_quote_reserves")))
            gap = slot - c.flow_slot
            if gap > 0:
                decay = 0.5 ** (gap / 240.0)
                c.buy_sol = int(c.buy_sol * decay)
                c.sell_sol = int(c.sell_sol * decay)
                c.flow_slot = slot
            user = e.get("user")
            is_buy = e.get("is_buy")
            sol_amt = as_int(e.get("sol_amount") or e.get("quote_amount"))
            if is_buy:
                if user:
                    c.buyers.add(user)
                c.buy_sol += sol_amt
            elif is_buy is not None:
                c.sell_sol += sol_amt
                if user and c.creator and user == c.creator:
                    c.dev_sold = True
        elif kind == "CompleteEvent":
            c.complete = True
            self.active.pop(mint, None)

    def apply_batch(self, batch):
        self.slot = as_int(batch.get("slot"), self.slot)
        if self.first_slot is None:
            self.first_slot = self.slot
        for f in batch.get("fills", []):
            order = self.pending.pop(f.get("client_id"), None)
            if order is not None:
                self.pending_mints.discard(order["mint"])
        account = batch.get("account", {})
        self.cash = as_int(account.get("cash_lamports"), self.cash)
        self.holdings = {}
        for p in account.get("positions", []):
            tokens = as_int(p.get("token_amount"))
            if tokens > 0:
                self.holdings[p["mint"]] = (tokens, as_int(p.get("cost_lamports")))
        for m in batch.get("marks", []):
            mint = m.get("mint")
            if not mint:
                continue
            c = self.coin(mint, as_int(m.get("slot"), self.slot))
            c.note_reserves(as_int(m.get("slot"), self.slot),
                            as_int(m.get("virtual_token_reserves")),
                            as_int(m.get("virtual_quote_reserves")),
                            as_int(m.get("real_token_reserves")),
                            as_int(m.get("real_quote_reserves")))
        for e in batch.get("events", []):
            self.apply_event(e)
        for mint in list(self.positions):
            if mint not in self.holdings and mint not in self.pending_mints:
                del self.positions[mint]
                self.exited_at[mint] = self.slot

    # ---------- valuation ----------
    def position_value(self, mint):
        tokens, _cost = self.holdings.get(mint, (0, 0))
        c = self.coins.get(mint)
        if tokens <= 0 or c is None or c.price <= 0:
            return 0
        return int(tokens * c.price)

    def equity(self):
        total = self.cash
        for mint in self.holdings:
            total += self.position_value(mint)
        return total

    def free_cash(self):
        free = self.cash
        for order in self.pending.values():
            free -= self.tx_fee
            if order["side"] == "buy":
                free -= order["quote_lamports"]
        return free

    def max_buy(self, coin):
        if coin.complete:
            return 0
        return coin.real_quote * self.max_order_bps // 10_000

    def make_order(self, side, mint, amount):
        self.order_seq += 1
        order = {"side": side, "client_id": "o%d" % self.order_seq, "mint": mint,
                 "max_slippage_bps": BUY_SLIPPAGE_BPS if side == "buy"
                 else SELL_SLIPPAGE_BPS}
        if side == "buy":
            order["quote_lamports"] = str(int(amount))
        else:
            order["token_amount"] = str(int(amount))
        return order

    def stake_scale(self, equity):
        """Drawdown governor: shrink hard well before the 50% guardrail."""
        if equity > self.peak_equity:
            self.peak_equity = equity
        dd = 1.0 - equity / self.capital if self.capital else 0.0
        if dd >= 0.34:
            return 0.0
        if dd >= 0.25:
            return 0.2
        if dd >= 0.16:
            return 0.45
        if dd >= 0.09:
            return 0.75
        return 1.0

    def decide(self):
        orders = []
        slot = self.slot
        elapsed = slot - (self.first_slot or slot)
        equity = self.equity()
        scale = self.stake_scale(equity)
        distinct = len(self.round_tripped)
        # pace: if mint dispersion lags the guardrail, loosen gates in steps
        pace = 0
        if elapsed > 18_000 and distinct < 22:
            pace = 1
        if elapsed > 42_000 and distinct < 30:
            pace = 2

        # ---- exits first: they free slots and cash for rotation ----
        for mint in sorted(self.holdings):
            if len(orders) >= self.max_orders:
                break
            if mint in self.pending_mints:
                continue
            tokens, cost = self.holdings[mint]
            value = self.position_value(mint)
            if cost <= 0 or value <= 0:
                continue
            pos = self.positions.get(mint)
            if pos is None:
                pos = Position(mint, slot)
                self.positions[mint] = pos
            if value > pos.peak_value:
                pos.peak_value = value
                pos.peak_slot = slot
            gain = value / cost - 1.0
            peak_gain = pos.peak_value / cost - 1.0 if cost else 0.0
            held = slot - pos.entry_slot
            coin = self.coins.get(mint)
            reason = None
            if coin is not None and coin.complete:
                reason = "complete"
            elif gain <= STOP_LOSS:
                reason = "stop"
            elif gain >= TAKE_PROFIT:
                reason = "take"
            elif peak_gain >= TRAIL_ARM and (
                    value <= pos.peak_value * (1.0 - TRAIL_DROP)
                    or gain <= TRAIL_FLOOR):
                reason = "trail"
            elif held >= TIME_STOP_SLOTS and gain < 0.12:
                reason = "time"
            elif slot - pos.peak_slot >= STAGNANT_SLOTS and gain < 0.04 \
                    and held > STAGNANT_SLOTS:
                reason = "stagnant"
            if reason:
                orders.append(self.make_order("sell", mint, tokens))
                self.pending_mints.add(mint)
                if mint in self.bought_mints:
                    self.round_tripped.add(mint)

        exposure = sum(cost for _t, cost in self.holdings.values())
        free = self.free_cash()
        target = int(max(TARGET_MIN_SOL * SOL, TARGET_FRAC * equity) * scale)

        # ---- pyramid adds, best gain first: winners absorb the clips ----
        if scale > 0 and target > 0:
            ranked = []
            for mint, (_tokens, cost) in self.holdings.items():
                if cost > 0:
                    ranked.append((-(self.position_value(mint) / cost), mint))
            ranked.sort()
            for _neg_ratio, mint in ranked:
                if len(orders) >= self.max_orders:
                    break
                if mint in self.pending_mints:
                    continue
                _tokens, cost = self.holdings[mint]
                if cost >= target:
                    continue
                coin = self.coins.get(mint)
                pos = self.positions.get(mint)
                if coin is None or pos is None or coin.complete or coin.dev_sold:
                    continue
                if slot - pos.last_add_slot < ADD_COOLDOWN_SLOTS:
                    continue
                value = self.position_value(mint)
                if cost > 0 and value / cost - 1.0 < ADD_MAX_DIP:
                    continue
                amount = min(self.max_buy(coin), target - cost, free - self.tx_fee)
                if amount < int(MIN_BUY_SOL * SOL):
                    continue
                if exposure + amount > MAX_EXPOSURE_FRAC * equity:
                    continue
                orders.append(self.make_order("buy", mint, amount))
                self.pending_mints.add(mint)
                free -= amount + self.tx_fee
                exposure += amount
                pos.last_add_slot = slot
                pos.adds += 1

        # ---- fresh entries from recently active curves ----
        committed = len(set(self.holdings) | {o["mint"] for o in self.pending.values()
                                              if o["side"] == "buy"})
        open_slots = self.max_positions - committed
        if open_slots > 0 and (scale > 0 or pace):
            min_real = MIN_REAL_SOL if pace == 0 else (0.55 if pace == 1 else 0.3)
            min_buyers = MIN_BUYERS if pace == 0 else (3 if pace == 1 else 2)
            min_growth = MIN_GROWTH if pace == 0 else (0.05 if pace == 1 else 0.0)
            min_flow = MIN_FLOW_RATIO if pace == 0 else 1.05
            max_age = MAX_AGE_SLOTS if pace == 0 else 24_000
            entry_target = target if target > 0 else int(0.35 * SOL)
            candidates = []
            stale = []
            for mint, last_slot in self.active.items():
                if slot - last_slot > 3_000:
                    stale.append(mint)
                    continue
                if mint in self.holdings or mint in self.pending_mints:
                    continue
                coin = self.coins[mint]
                if coin.complete or (coin.dev_sold and pace == 0):
                    continue
                born = coin.created_slot if coin.created_slot is not None \
                    else coin.first_slot
                age = slot - born
                if age < MIN_AGE_SLOTS or age > max_age:
                    continue
                real_sol = coin.real_quote / SOL
                if real_sol < min_real or real_sol > MAX_REAL_SOL:
                    continue
                if len(coin.buyers) < min_buyers and coin.trades < min_buyers * 2:
                    continue
                growth = coin.growth(slot)
                if growth < min_growth:
                    continue
                flow = (coin.buy_sol + 1) / (coin.sell_sol + 1)
                if coin.buy_sol > 0 and flow < min_flow:
                    continue
                if slot - self.exited_at.get(mint, -10**9) < REENTRY_COOLDOWN:
                    continue
                if self.max_buy(coin) < int(MIN_BUY_SOL * SOL):
                    continue
                score = growth * 2.2 + min(len(coin.buyers), 40) * 0.035 \
                    + min(real_sol, 40.0) * 0.012 + min(flow, 6.0) * 0.09 \
                    + min(coin.trades, 300) * 0.001
                candidates.append((score, mint))
            for mint in stale:
                del self.active[mint]
            candidates.sort(key=lambda item: (-item[0], item[1]))
            for _score, mint in candidates:
                if open_slots <= 0 or len(orders) >= self.max_orders:
                    break
                coin = self.coins[mint]
                amount = min(self.max_buy(coin), entry_target, free - self.tx_fee)
                if amount < int(MIN_BUY_SOL * SOL):
                    continue
                if exposure + amount > MAX_EXPOSURE_FRAC * equity and pace == 0:
                    continue
                orders.append(self.make_order("buy", mint, amount))
                self.pending_mints.add(mint)
                self.bought_mints.add(mint)
                self.positions[mint] = Position(mint, slot)
                free -= amount + self.tx_fee
                exposure += amount
                open_slots -= 1
        for order in orders:
            stored = dict(order)
            if stored["side"] == "buy":
                stored["quote_lamports"] = int(stored["quote_lamports"])
            self.pending[order["client_id"]] = stored
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            if bot is None:
                bot = Bot({})
            bot.apply_batch(msg)
            orders = bot.decide()
            out.write(json.dumps({"type": "reply", "seq": msg.get("seq"),
                                  "orders": orders}, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
