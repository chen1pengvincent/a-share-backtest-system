"""Local previews, explicit submissions, and publication; never auto-run drafts."""
import uuid

from .ai import DeepSeek, explanation_preview, strategy_preview
from .ai_budget import AIError, Budget, KEY_SERVICE, RESERVE, money
from .build_info import build_identity
from .data import make_demo_snapshot
from .store import digest, canonical


def approved_explanation(store, run_id):
    run = store.get_document(run_id)
    if run["kind"] != "run":
        raise AIError("AI_SYNTHETIC_ONLY", "请选择本机合成账户回测。")
    snapshot = store.get_document(run.get("snapshot_id", ""))
    # Evidence strings alone are insufficient for a privacy boundary. This
    # round only allows the built-in reproducible synthetic fixture's identity.
    demo = make_demo_snapshot()
    if snapshot["kind"] != "snapshot" or snapshot["id"] != demo["id"]:
        raise AIError("AI_SYNTHETIC_ONLY", "本轮只允许内置、可重建的合成快照结果外发；其他资料未发送。")
    # A valid migration hash is not proof of a result's origin. Reconstruct
    # locally from the public synthetic fixture; never run imported Python in
    # a preview or silently forward a relabelled real account's metrics.
    expected = run.get("result", {})
    spec = expected.get("manifest", {}).get("spec")
    if not isinstance(spec, dict) or not isinstance(spec.get("strategy"), dict) or spec["strategy"].get("kind") not in {"buy_hold", "moving_average", "targets"}:
        raise AIError("AI_RECOMPUTE_REQUIRED", "本轮解释只接受可安全复算的内置持有、均线或明确目标账户；请先运行本机合成回测。")
    if len(canonical(spec)) > 256*1024:
        raise AIError("AI_RECOMPUTE_REQUIRED", "冻结策略超出本轮合成解释规格上限。")
    from .engine import run_backtest
    from .contracts import ResearchBlocked
    try:
        actual = run_backtest(spec, demo)
    except (ResearchBlocked, ValueError, TypeError, KeyError):
        raise AIError("AI_RECOMPUTE_REQUIRED", "本机合成复算未通过，未外发原结果。") from None
    if digest(actual) != digest(expected):
        raise AIError("AI_RESULT_MISMATCH", "结果与本机内置合成数据复算不一致，可能来自其他资料或旧算法；未外发，请先运行新合成回测。")
    return explanation_preview(run)


def create_preview(store, body):
    if body.get("purpose") == "strategy_draft" and set(body) == {"purpose", "text"}:
        preview = strategy_preview(body["text"])
        references = {}
    elif body.get("purpose") == "synthetic_explanation" and set(body) == {"purpose", "run_id"}:
        preview = approved_explanation(store, body["run_id"])
        references = {"run_id": body["run_id"]}
    else:
        raise AIError("AI_INPUT_SCOPE", "仅接受主动提交的策略文字或内置合成运行引用，不能附带额外资料。")
    return store.add_document("ai_preview", {**preview, **references,
        "external_payload_sha256": digest(preview), "per_request_reservation_cny": money(RESERVE),
        "notice": "将向 DeepSeek 官方接口发送下列完整消息；按次数和费用总额双重限额，无自动重试。预览本身没有付费调用。"})


def stage_key(key, budget=None):
    budget = budget or Budget()
    summary = budget.summary()
    if summary["closed"]:
        raise AIError("AI_ROUND_CLOSED", "本轮授权已关闭；不发起付费连接验证。")
    if not isinstance(key, str) or not 8 <= len(key) <= 512 or any(ord(c)<33 or ord(c)>126 for c in key):
        raise AIError("AI_KEY_FORMAT", "API Key 格式无效，未保存。")
    account = "candidate-"+uuid.uuid4().hex
    budget.vault.put(KEY_SERVICE, account, key)
    return account


def execute_ai(store, task, *, client=None):
    client = client or DeepSeek()
    cancelled = lambda: store.task(task["id"])["cancel_requested"]
    if task["kind"] == "ai_credential":
        candidate = task["payload"]["candidate_account"]
        if not isinstance(candidate, str) or not candidate.startswith("candidate-"):
            raise AIError("AI_KEY_REFERENCE", "候选凭据引用无效。")
        workspace_id = store.meta("instance_id")
        root_task_id = task["payload"].get("root_task_id", task["id"])
        operation = client.budget.credential_operation(candidate, workspace_id=workspace_id, root_task_id=root_task_id)
        # Keep one authenticated budget session through validation, activation
        # and publication. A status reader cannot steal the lock after payment.
        with client.budget.session() as session:
            activation = client.budget.activation_for(workspace_id=workspace_id, root_task_id=root_task_id,
                                                       account=candidate, session=session)
            if activation is not None:
                store.publish_result(task["id"], {"status": "activation_reconciled", "activation": activation,
                    "api_request_performed": False, "message": "已核对之前持久保存的凭据切换；没有再次付费验证。"})
                return
            result = client.budget.validated_credential_probe(candidate, workspace_id=workspace_id,
                                                               root_task_id=root_task_id, session=session)
            api_request_performed = result is None
            if result is None:
                preview = {"purpose": "credential_probe", "messages": [{"role": "user", "content": '仅作合成连接测试。请只输出JSON：{"synthetic_connection_test":true}'}]}
                result = client.call(preview, cancelled=cancelled, candidate_account=candidate,
                                     session=session, credential_operation=operation)
            # Cancellation that wins this store lock first keeps the old key.
            # A later cancellation observes the complete successful operation.
            with store.freeze():
                current = store.task(task["id"])
                if current["cancel_requested"] or current["status"] != "running":
                    raise AIError("AI_CANCELLED", "凭据验证已取消，原凭据保持不变。")
                activation = client.budget.activate_candidate(candidate, workspace_id=workspace_id,
                    root_task_id=root_task_id, attempt_id=result["ai_attempt_id"], session=session)
                store.publish_result(task["id"], {"status": "verified" if api_request_performed else "validation_reconciled",
                    "ai_attempt_id": result["ai_attempt_id"], "activation": activation,
                    "api_request_performed": api_request_performed,
                    "message": ("候选凭据已通过合成连接校验并安全切换；这不等于AI功能验收完成。" if api_request_performed else
                                "已核对与本次凭据绑定的已完成验证并完成切换；没有再次付费验证。")})
        return
    doc = store.get_document(task["payload"]["preview_id"])
    if doc["kind"] != "ai_preview":
        raise AIError("AI_PREVIEW_REQUIRED", "缺少本机生成的外发预览。")
    if doc["purpose"] == "strategy_draft":
        preview = strategy_preview(doc["user_text"])
        kind = "draft"
    elif doc["purpose"] == "synthetic_explanation":
        preview = approved_explanation(store, doc["run_id"])
        kind = "ai_explanation"
    else:
        raise AIError("AI_PURPOSE", "所选用途不在授权范围。")
    if digest(preview) != doc["external_payload_sha256"]:
        raise AIError("AI_PREVIEW_CHANGED", "当前发送内容与已确认预览不一致，请重新预览。")
    output = client.call(preview, cancelled=cancelled)
    identity = "ai-result-"+task["id"]
    store.publish_result(task["id"], {"id": identity, "purpose": doc["purpose"]}, kind=kind,
        payload={**output, "preview_id": doc["id"], "task_id": task["id"], "provenance": build_identity(),
                 **({"run_id": doc["run_id"]} if kind == "ai_explanation" else {})}, document_id=identity)
