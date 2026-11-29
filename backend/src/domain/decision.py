"""Handoff criterion for 风洞导流片流态识别."""


RULE = {"metric": 'graph_agreement', "operator": '>=', "threshold": 0.81,
        "success_action": 'release_vane_flow_modes', "fallback_action": 'repeat_interleaved_wind_sweeps'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
