from dataclasses import dataclass


@dataclass(frozen=True)
class RiskResult:
    accepted: bool
    rr: float | None
    position_size: float | None
    risk_amount: float | None
    reason: str | None = None


def evaluate_risk(
    *, direction: str, entry: float, stop: float, final_target: float,
    deposit: float, risk_pct: float, min_rr: float = 3.0,
    fee_rate: float = 0.001, slippage_rate: float = 0.0005,
) -> RiskResult:
    values = (entry, stop, final_target, deposit, risk_pct, min_rr, fee_rate, slippage_rate)
    if (
        any(value <= 0 for value in values[:6])
        or risk_pct > 1
        or fee_rate < 0
        or slippage_rate < 0
        or direction not in {"long", "short"}
    ):
        return RiskResult(False, None, None, None, "invalid_risk_inputs")
    stop_distance = abs(entry - stop)
    if stop_distance == 0:
        return RiskResult(False, None, None, None, "invalid_stop_distance")
    reward = final_target - entry if direction == "long" else entry - final_target
    risk = entry - stop if direction == "long" else stop - entry
    if reward <= 0 or risk <= 0:
        return RiskResult(False, None, None, None, "invalid_trade_levels")
    rr = reward / risk
    risk_amount = deposit * risk_pct
    # Include estimated entry/exit costs in the amount at risk per unit.
    cost_per_unit = entry * (fee_rate * 2 + slippage_rate * 2)
    position_size = risk_amount / (stop_distance + cost_per_unit)
    if rr < min_rr:
        return RiskResult(False, rr, position_size, risk_amount, "rr_below_minimum")
    return RiskResult(True, rr, position_size, risk_amount)
