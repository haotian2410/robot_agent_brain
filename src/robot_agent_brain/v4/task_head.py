"""Local task readouts. Vision must not receive the simulation domain template."""

import hashlib

from ..models.route_readout import TEMPLATE_SHA, request

TASK_LABELS = ("PickUp", "PickAndPlace", "Open", "Close", "standard")
VISION_TEMPLATE = (
    "<|im_start|>system\n仅将明确、独立且能一步完成的单物体指令归为抓起、抓放、打开或关闭，其他归为常规任务。"
    "<|im_end|>\n<|im_start|>user\n{}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n意图："
)


def template_sha(visual):
    return (
        hashlib.sha256(VISION_TEMPLATE.encode()).hexdigest() if visual else TEMPLATE_SHA
    )


def embedding_request(model, texts, visual):
    body = request(model, texts)
    if visual:
        body["input"] = [VISION_TEMPLATE.format(t) for t in texts]
    return body


def classify(matrix, task_head, margin, domain=None, domain_margin=0.3):
    """Scores and abstentions. The two sim heads consume exactly the same matrix."""
    from ..models.route_readout import LABELS

    result = []
    for row in task_head.scores(matrix).tolist():
        a, b, *_ = sorted(row, reverse=True)
        winner = TASK_LABELS[row.index(a)]
        result.append(
            dict(
                raw_task=winner,
                margin=a - b,
                scores=dict(zip(TASK_LABELS, row)),
                task=winner if a - b >= margin else "standard",
            )
        )
    if domain is not None:
        for log, row in zip(result, domain.scores(matrix).tolist(), strict=True):
            a, b, *_ = sorted(row, reverse=True)
            log.update(domain=LABELS[row.index(a)], domain_margin=a - b)
            if log["domain"] != "robot_task" or a - b < domain_margin:
                log["task"] = "standard"
    return result
