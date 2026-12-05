from app.business.roi import ROIInputs, compute_roi


def test_break_even_rate_gives_zero_savings():
    i = ROIInputs()
    be = compute_roi(i)["break_even_automation_rate"]
    at_be = compute_roi(ROIInputs(automation_rate=be))
    # break-even rate is rounded to 0.1%, i.e. up to ~$65/month at default volume
    assert abs(at_be["monthly_net_savings"]) < 0.001 * at_be["baseline_monthly_cost"]


def test_no_payback_when_losing_money():
    r = compute_roi(ROIInputs(automation_rate=0.0))
    assert r["monthly_net_savings"] < 0 and r["payback_months"] is None
