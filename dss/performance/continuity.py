"""绩效只读投影。原始成交、持仓和每次发布的版本归属始终保留。"""
from dss.performance.observations import empty_group, group_key


def _key(identities, run, sid):
    info = identities.get(run, {})
    if sid is None:
        return info.get("portfolio", run)
    return info.get("strategies", {}).get(sid, run)


def project(points, identities, sid=None):
    rows = []
    for point in points:
        run = point["run_id"]
        active = _key(identities, run, sid)
        if sid is not None and sid not in identities.get(run, {}).get("strategies", {}):
            active = "inactive"
        groups = {}
        for g in point["groups"].values():
            strategy = g["strategy_id"]
            if sid is not None and sid != strategy:
                continue
            owner = _key(identities, g["run_id"], sid)
            key = group_key(strategy, owner)
            if key not in groups:
                groups[key] = empty_group(strategy, g["version"], owner)
                groups[key]["net_pnl"] = 0.
            target = groups[key]
            for field in ("realized", "floating", "exposure", "fees", "slippage", "net_pnl", "orders"):
                target[field] = round(target[field] + g[field], 2)
            target["trades"].extend(g["trades"])
        row = dict(point, software_run=run, run_id=active, groups=groups)
        if sid is not None:
            # 与历史分策略口径一致，基于初始本金计算实际净贡献。
            row["equity"] = round(row["initial"] + sum(g["net_pnl"] for g in groups.values()), 2)
        rows.append(row)
    return rows


def stage_start(rows):
    current = rows[-1]["run_id"]
    return next((i+1 for i in range(len(rows)-2, -1, -1) if rows[i]["run_id"] != current), 0)


def change(rows, identities):
    if len(rows) == 1:
        return dict(reset=False, reason="首次观察")
    old, new = rows[-2:]
    if old["run_id"] == new["run_id"]:
        reason = ("软件更新，交易规则等价" if old["software_run"] != new["software_run"]
                  else "规则未变")
        return dict(reset=False, reason=reason)
    a, b = (identities.get(r["software_run"], {}).get("components", {}) for r in (old, new))
    reason = "、".join(k for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k))
    return dict(reset=True, reason=reason or "验证身份变化或缺少等价证据")
