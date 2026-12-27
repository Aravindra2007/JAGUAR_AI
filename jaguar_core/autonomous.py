"""
Jaguar AI — Autonomous Mode.

Given a goal like "Apply to 10 internships", this:
  1. Asks the planner to decompose it into steps.
  2. Filters and adapts those steps using user preferences + memory.
  3. Walks them through the plan executor.
  4. Stores every result so the user can ask later "did my apps go?"
  5. Speaks / returns a short summary.

It is intentionally synchronous and conservative - it never claims
success the browser automation didn't actually achieve. Results are
persisted to the SQLite log and to long-term vector memory, so the
agent improves recall across sessions.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import state
from action_authorization import (
    action_fingerprint,
    issue_action_grant,
    requires_confirmation,
)

from . import memory
from .executor import ExecutionReport, PlanExecutor, StepReport
from .planner import Plan, make_plan

# ---------------------------------------------------------------
# Active-job tracking
# ---------------------------------------------------------------

_ACTIVE_JOBS: dict[str, AutonomousJob] = {}
_PENDING_ACTIONS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_CONFIRMATION_TTL_SECONDS = 300


@dataclass
class AutonomousJob:
    id: str
    goal: str
    user_id: str = ""
    status: str = "pending"  # pending | running | done | error
    started_at: float = 0.0
    finished_at: float = 0.0
    plan: Plan | None = None
    report: ExecutionReport | None = None
    summary: str = ""
    progress: float = 0.0
    error: str | None = None
    pending_confirmation: dict[str, str] | None = None
    execution_options: dict[str, Any] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "goal": self.goal,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed": round(max(self.finished_at, time.time()) - self.started_at, 3)
            if self.started_at
            else 0,
            "progress": round(self.progress, 3),
            "summary": self.summary,
            "plan": self.plan.to_dict() if self.plan else None,
            "report": self.report.to_dict() if self.report else None,
            "error": self.error,
            "pending_confirmation": self.pending_confirmation,
        }


def _new_job(goal: str, user_id: str) -> AutonomousJob:
    job_id = f"job_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
    job = AutonomousJob(id=job_id, goal=goal, user_id=user_id)
    with _JOBS_LOCK:
        _ACTIVE_JOBS[job_id] = job
    return job


def get_job(job_id: str, *, user_id: str | None = None) -> AutonomousJob | None:
    owner = str(user_id or state.get_current_user_id() or "")
    with _JOBS_LOCK:
        job = _ACTIVE_JOBS.get(job_id)
        return job if job and owner and job.user_id == owner else None


def list_jobs(
    limit: int = 50,
    *,
    user_id: str | None = None,
) -> list[AutonomousJob]:
    owner = str(user_id or state.get_current_user_id() or "")
    if not owner:
        return []
    with _JOBS_LOCK:
        owned_jobs = (job for job in _ACTIVE_JOBS.values() if job.user_id == owner)
        return sorted(owned_jobs, key=lambda j: j.started_at, reverse=True)[:limit]


def prune_old_jobs(keep_last: int = 50):
    with _JOBS_LOCK:
        jobs = sorted(_ACTIVE_JOBS.values(), key=lambda j: j.started_at, reverse=True)
        for old in jobs[keep_last:]:
            _ACTIVE_JOBS.pop(old.id, None)


# ---------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------


def run_autonomous_goal(
    goal: str,
    *,
    user_id: str | None = None,
    llm_provider: str = "OpenAI",
    llm_api_key: str = "",
    llm_model: str = "",
    llm_temperature: float = 0.3,
    ollama_host: str | None = None,
    headless_browser: bool = False,
    background: bool = False,
) -> AutonomousJob:
    """Plan and execute an autonomous goal.

    Parameters
    ----------
    background
        If True, execute on a daemon thread and return the job
        immediately. The caller can poll `get_job(job_id)` to follow
        progress.
    """
    goal = (goal or "").strip()
    if not goal:
        raise ValueError("Empty goal")
    owner = str(user_id or state.get_current_user_id() or "")
    if not owner:
        raise ValueError("An authenticated user is required for autonomous tasks.")

    # Recall anything we've done before that looks similar - the
    # context block is forwarded to the planner so "do like last
    # time" works on a fresh goal.
    ctx = memory.recall_context_block(goal, top_k=4, user_id=owner)

    plan = make_plan(
        goal,
        provider=llm_provider,
        api_key=llm_api_key,
        model=llm_model,
        temperature=llm_temperature,
        ollama_host=ollama_host,
        memory_context=ctx or None,
    )
    job = _new_job(goal, owner)
    job.plan = plan
    job.started_at = time.time()

    job.execution_options = {
        "headless_browser": headless_browser,
        "llm_provider": llm_provider,
        "llm_api_key": llm_api_key,
        "llm_model": llm_model,
        "llm_temperature": llm_temperature,
        "ollama_host": ollama_host,
    }

    if background:
        threading.Thread(target=_execute_job, args=(job, 0), daemon=True).start()
        return job

    _execute_job(job, 0)
    return job


def _step_payload(step) -> dict[str, Any]:
    return {
        "description": step.description,
        "target": step.target,
        "params": step.params or {},
    }


def _pause_for_confirmation(job, step, step_index, report, total):
    token = uuid.uuid4().hex
    action = step.action.casefold()
    payload = _step_payload(step)
    prompt = (
        f"Allow Jaguar to perform this higher-risk action: "
        f"{step.description or action}? Say yes to continue or no to cancel."
    )
    pending = {
        "job_id": job.id,
        "user_id": job.user_id,
        "step_index": step_index,
        "action": action,
        "fingerprint": action_fingerprint(action, payload),
        "expires_at": time.time() + _CONFIRMATION_TTL_SECONDS,
    }
    with _JOBS_LOCK:
        now = time.time()
        expired = [
            pending_token
            for pending_token, item in _PENDING_ACTIONS.items()
            if item["expires_at"] <= now
        ]
        for pending_token in expired:
            _PENDING_ACTIONS.pop(pending_token, None)
        _PENDING_ACTIONS[token] = pending
        job.pending_confirmation = {
            "token": token,
            "action": action,
            "prompt": prompt,
        }
        job.status = "awaiting_confirmation"
        job.report = report
        job.progress = max(0.0, (step_index - 1) / max(1, total))


def _execute_job(job, start_index, authorization_token=""):
    job.status = "running"
    job.pending_confirmation = None
    options = job.execution_options
    executor = PlanExecutor(
        headless_browser=options.get("headless_browser", False),
        llm_provider=options.get("llm_provider", "OpenAI"),
        llm_api_key=options.get("llm_api_key", ""),
        llm_model=options.get("llm_model", ""),
        llm_temperature=options.get("llm_temperature", 0.3),
        ollama_host=options.get("ollama_host"),
        user_id=job.user_id,
    )
    try:
        total = max(1, len(job.plan.steps))
        report = job.report or ExecutionReport(
            goal=job.goal,
            started_at=time.time(),
            finished_at=time.time(),
        )
        for index in range(start_index, len(job.plan.steps)):
            step = job.plan.steps[index]
            action = step.action.casefold()
            payload = _step_payload(step)
            if (
                requires_confirmation("plan", action, payload)
                and not authorization_token
            ):
                _pause_for_confirmation(job, step, index, report, total)
                return

            sr = _run_step_with_progress(
                executor,
                step,
                report,
                index + 1,
                total,
                job,
                authorization_token=authorization_token,
            )
            authorization_token = ""
            report.steps.append(sr)
            if not sr.ok and (
                action in {"open_website", "search", "apply_jobs", "apply_job"}
                or sr.data.get("authorization_required")
            ):
                report.ok = False
            job.progress = (index + 1) / total
            if action == "done":
                break

        report.finished_at = time.time()
        report.summary = _summarize(report)
        job.report = report
        job.summary = report.summary
        job.status = "done" if report.ok else "error"
        job.finished_at = time.time()
        memory.log_result(
            kind="autonomous_goal",
            title=job.goal,
            detail=report.summary,
            status=job.status,
            user_id=job.user_id,
        )
    except (
        KeyError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as error:
        job.status = "error"
        job.error = str(error)
        job.finished_at = time.time()
    finally:
        executor.close()


def confirm_autonomous_action(job_id, token, decision, user_id):
    owner = str(user_id or "")
    with _JOBS_LOCK:
        pending = _PENDING_ACTIONS.get(token)
        job = _ACTIVE_JOBS.get(job_id)
        if pending is None:
            return None
        if pending["expires_at"] <= time.time():
            _PENDING_ACTIONS.pop(token, None)
            if job is not None and job.user_id == owner:
                job.pending_confirmation = None
                job.status = "error"
                job.error = "The authorization request expired."
                job.finished_at = time.time()
            return None
        if (
            job is None
            or pending["job_id"] != job_id
            or pending["user_id"] != owner
            or job.user_id != owner
        ):
            return None
        _PENDING_ACTIONS.pop(token, None)
        job.pending_confirmation = None

    approved = (decision or "").strip().casefold() in {
        "yes",
        "y",
        "true",
        "approve",
    }
    if not approved:
        report = job.report
        step = job.plan.steps[pending["step_index"]]
        report.steps.append(
            StepReport(
                step.id,
                step.action,
                step.description,
                False,
                "Cancelled by user.",
            )
        )
        report.ok = False
        report.finished_at = time.time()
        report.summary = _summarize(report)
        job.summary = report.summary
        job.status = "cancelled"
        job.error = "The user denied the requested action."
        job.finished_at = time.time()
        job.report = report
        return job

    step = job.plan.steps[pending["step_index"]]
    grant = issue_action_grant(
        owner,
        "plan",
        pending["action"],
        pending["fingerprint"],
    )
    _execute_job(job, pending["step_index"], authorization_token=grant)
    return job


def resolve_autonomous_confirmation(token, decision, user_id=None):
    with _JOBS_LOCK:
        pending = _PENDING_ACTIONS.get(token)
        if pending is None:
            return None
        job_id = pending["job_id"]
    job = confirm_autonomous_action(
        job_id,
        token,
        decision,
        user_id=user_id,
    )
    if job is None:
        return "That action is unavailable for this account."
    if job.pending_confirmation:
        return {
            "type": "needs_confirmation",
            "envelope": dict(job.pending_confirmation),
        }
    return job.summary or job.error or "The task was cancelled."


def _run_step_with_progress(
    executor: PlanExecutor,
    step,
    report: ExecutionReport,
    idx: int,
    total: int,
    job: AutonomousJob,
    *,
    authorization_token: str = "",
) -> StepReport:
    """Wrapper around the executor's _run_step so we can advance the
    job's progress bar after each step."""
    sr = executor._run_step(
        step,
        report,
        authorization_token=authorization_token,
    )
    return sr


def _summarize(report: ExecutionReport) -> str:
    ok_count = sum(1 for s in report.steps if s.ok)
    total = len(report.steps)
    last = report.steps[-1].message if report.steps else ""
    return f"{ok_count}/{total} steps OK. {last}".strip()
