"""
Jaguar AI — Mobile-Ready Backend (FastAPI).

A second HTTP surface, alongside the existing Flask GUI, designed for
mobile clients (Flutter, React Native, SwiftUI, etc.) and for
external integrations. Every endpoint returns JSON.

Endpoints:
  GET  /                     service banner + version
  GET  /health               liveness probe
  POST /chat                 free-form chat (text in, text out)
  POST /voice                transcribe + reply (audio in, text out)
                             (Whisper if installed, else placeholder)
  POST /task                 plan + execute a multi-step goal
  GET  /task/{job_id}        poll an autonomous job
  GET  /tasks                list recent autonomous jobs
  POST /memory/recall        semantic recall over long-term memory
  GET  /preferences          read user preferences
  POST /preferences          update user preferences
  POST /tts                  text-to-speech (returns base64 audio)

The FastAPI app reuses the existing llm_client, personality engine,
planner, executor, and autonomous runner, so behaviour stays
consistent between the GUI and the mobile API.
"""

from __future__ import annotations

import base64
import io
import os
import subprocess

# Reuse existing LLM router + new core modules.
import sys
import tempfile
import time
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, ValidationError

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import agents
import db
from jaguar_core import memory, personality
from jaguar_core.autonomous import (
    confirm_autonomous_action,
    get_job,
    list_jobs,
    run_autonomous_goal,
)
from llm_client import LLMError, ask

APP_NAME = "Jaguar AI Mobile API"
APP_VERSION = "1.0.0"
_bearer_auth = HTTPBearer(auto_error=False)


def _handle_chat(
    text: str,
    cfg: LLMConfig,
    user: dict[str, Any],
    source: str = "mobile",
) -> ChatResponse:
    """Shared chat logic used by /chat and /voice so both go through the
    same authentication, LLM, and persistence path."""
    agent_key = agents.pick_agent(text)
    system_prompt = personality.build_system_prompt(
        base_prompt="You are Jaguar, an autonomous voice/text AI assistant.",
        agent_specialization=agents.system_prompt_for(agent_key, ""),
        preferences=memory.get_preferences(user_id=str(user["id"])),
    )
    ctx = memory.recall_context_block(
        text,
        top_k=4,
        user_id=str(user["id"]),
    )
    if ctx:
        system_prompt += f"\n\n{ctx}"

    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    messages.append({"role": "user", "content": text})

    t0 = time.time()
    try:
        reply = ask(
            cfg.provider,
            messages,
            api_key=cfg.api_key,
            model=cfg.model,
            temperature=cfg.temperature,
            stream=False,
            ollama_host=cfg.ollama_host,
        )
    except LLMError as e:
        raise HTTPException(502, f"LLM error: {e}")

    reply_text = (reply or "").strip() or "I'm not sure how to respond to that."

    # Persistence must never block the response to the user.
    try:
        db.save_chat_message(
            str(user["id"]),
            text,
            reply_text,
            source=source,
        )
    except (db.DBError, db.StorageError) as e:
        print(f"[mobile_api] save_chat_message failed: {e}")

    return ChatResponse(
        reply=reply_text,
        agent=agent_key,
        recalled_context=ctx,
        elapsed=round(time.time() - t0, 3),
    )


def _authenticated_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_auth)],
) -> dict[str, Any]:
    if credentials is None or credentials.scheme.casefold() != "bearer":
        raise HTTPException(401, "A Firebase ID token is required.")
    try:
        claims = db.verify_firebase_id_token(credentials.credentials)
    except db.DBError as error:
        raise HTTPException(401, str(error)) from error

    email = str(claims.get("email") or "").strip().lower()
    if not email or claims.get("email_verified") is not True:
        raise HTTPException(403, "A verified Firebase email is required.")
    try:
        user = db.get_user_by_email(email)
    except db.DBError as error:
        raise HTTPException(503, "Jaguar account lookup is unavailable.") from error
    if user is None:
        raise HTTPException(403, "No Jaguar account is linked to this Firebase user.")
    return user


# ---------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------


class LLMConfig(BaseModel):
    provider: str = "OpenAI"
    api_key: str = ""
    model: str = ""
    temperature: float = 0.7
    ollama_host: str | None = None


class ChatRequest(BaseModel):
    text: str = Field(..., description="User's message.")
    config: LLMConfig | None = None
    history: list[dict[str, str]] | None = None


class ChatResponse(BaseModel):
    reply: str
    agent: str
    recalled_context: str = ""
    elapsed: float = 0.0


class TaskRequest(BaseModel):
    goal: str = Field(..., description="High-level goal to plan + execute.")
    config: LLMConfig | None = None
    background: bool = True
    headless_browser: bool = False


class TaskResponse(BaseModel):
    job_id: str
    goal: str
    status: str
    plan: dict[str, Any] | None = None
    report: dict[str, Any] | None = None
    summary: str = ""
    progress: float = 0.0
    error: str | None = None
    pending_confirmation: dict[str, str] | None = None


class TaskConfirmationRequest(BaseModel):
    token: str
    decision: str


class VoiceResponse(BaseModel):
    transcript: str
    reply: str
    agent: str


class RecallRequest(BaseModel):
    query: str
    top_k: int = 5
    kind: str | None = None


class RememberRequest(BaseModel):
    text: str
    kind: str = "project"
    metadata: dict[str, Any] = Field(default_factory=dict)
    importance: float = 0.5
    approved: bool = False


class MemoryUpdateRequest(BaseModel):
    text: str


class RecallResponse(BaseModel):
    query: str
    entries: list[dict[str, Any]]


class PreferenceUpdate(BaseModel):
    tone: str | None = None
    communication_style: str | None = None
    language: str | None = None
    name: str | None = None
    interests: list[str] | None = None
    default_search_engine: str | None = None
    wake_word: str | None = None


class TTSRequest(BaseModel):
    text: str
    language: str = "English"


class TTSResponse(BaseModel):
    audio_base64: str
    mime: str = "audio/mp3"


# ---------------------------------------------------------------
# App factory
# ---------------------------------------------------------------


def create_app() -> FastAPI:
    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        description=(
            "Mobile-ready HTTP API for the Jaguar AI agent. Plug a "
            "Flutter / React Native / native mobile client straight in."
        ),
    )

    # CORS origins from environment. Comma-separated list, e.g.
    # JAGUAR_CORS_ORIGINS="https://app.example.com,http://localhost:3000"
    # In production (JAGUAR_ENV=production), the default is an empty
    # list — no wildcard — so the API only accepts configured origins.
    _cors_origins_raw = os.getenv("JAGUAR_CORS_ORIGINS", "")
    if _cors_origins_raw.strip():
        _cors_origins = [
            origin.strip() for origin in _cors_origins_raw.split(",") if origin.strip()
        ]
    elif os.getenv("JAGUAR_ENV", "").lower() == "production":
        _cors_origins = []
    else:
        _cors_origins = [
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:8501",
            "http://127.0.0.1:8501",
        ]

    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    register_routes(app)
    return app


# ---------------------------------------------------------------
# Routes
# ---------------------------------------------------------------


def register_routes(app: FastAPI) -> None:

    @app.get("/")
    def root() -> dict[str, Any]:
        return {
            "service": APP_NAME,
            "version": APP_VERSION,
            "endpoints": [
                "/health",
                "/chat",
                "/voice",
                "/task",
                "/task/{job_id}",
                "/tasks",
                "/memory",
                "/memory/recall",
                "/preferences",
                "/preferences/tone",
                "/tts",
            ],
        }

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "time": time.time(),
            "memory_backend": _memory_backend_name(),
        }

    # -------------------------
    # Chat
    # -------------------------

    @app.post("/chat", response_model=ChatResponse)
    def chat(
        req: ChatRequest,
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
    ) -> ChatResponse:
        text = (req.text or "").strip()
        if not text:
            raise HTTPException(400, "Empty text.")

        return _handle_chat(
            text=text,
            cfg=req.config or LLMConfig(),
            user=user,
            source="mobile",
        )

    # -------------------------
    # Voice (Whisper STT + LLM)
    # -------------------------

    @app.post("/voice", response_model=VoiceResponse)
    async def voice(
        audio: Annotated[UploadFile, File(...)],
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
        config: Annotated[str, Form()] = "{}",
    ) -> VoiceResponse:
        import json as _json

        try:
            cfg = LLMConfig(**_json.loads(config or "{}"))
        except (ValueError, TypeError, ValidationError):
            cfg = LLMConfig()

        data = await audio.read()
        transcript = _transcribe(data)

        # Run the same /chat logic on the transcript (no DI bypass).
        chat_resp = _handle_chat(
            text=transcript,
            cfg=cfg,
            user=user,
            source="voice",
        )
        return VoiceResponse(
            transcript=transcript,
            reply=chat_resp.reply,
            agent=chat_resp.agent,
        )

    # -------------------------
    # Task (autonomous)
    # -------------------------

    @app.post("/task", response_model=TaskResponse)
    def task(
        req: TaskRequest,
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
    ) -> TaskResponse:
        cfg = req.config or LLMConfig()
        job = run_autonomous_goal(
            goal=req.goal,
            llm_provider=cfg.provider,
            llm_api_key=cfg.api_key,
            llm_model=cfg.model,
            llm_temperature=cfg.temperature,
            ollama_host=cfg.ollama_host,
            headless_browser=req.headless_browser,
            background=req.background,
            user_id=str(user["id"]),
        )
        return TaskResponse(
            job_id=job.id,
            goal=job.goal,
            status=job.status,
            plan=job.plan.to_dict() if job.plan else None,
            report=job.report.to_dict() if job.report else None,
            summary=job.summary,
            progress=job.progress,
            error=job.error,
            pending_confirmation=job.pending_confirmation,
        )

    @app.get("/task/{job_id}", response_model=TaskResponse)
    def task_status(
        job_id: str,
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
    ) -> TaskResponse:
        job = get_job(job_id, user_id=str(user["id"]))
        if not job:
            raise HTTPException(404, "Unknown job_id.")
        return TaskResponse(
            job_id=job.id,
            goal=job.goal,
            status=job.status,
            plan=job.plan.to_dict() if job.plan else None,
            report=job.report.to_dict() if job.report else None,
            summary=job.summary,
            progress=job.progress,
            error=job.error,
            pending_confirmation=job.pending_confirmation,
        )

    @app.post("/task/{job_id}/confirm", response_model=TaskResponse)
    def task_confirm(
        job_id: str,
        req: TaskConfirmationRequest,
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
    ) -> TaskResponse:
        job = confirm_autonomous_action(
            job_id,
            req.token,
            req.decision,
            user_id=str(user["id"]),
        )
        if not job:
            raise HTTPException(404, "Pending action not found.")
        return TaskResponse(
            job_id=job.id,
            goal=job.goal,
            status=job.status,
            plan=job.plan.to_dict() if job.plan else None,
            report=job.report.to_dict() if job.report else None,
            summary=job.summary,
            progress=job.progress,
            error=job.error,
            pending_confirmation=job.pending_confirmation,
        )

    @app.get("/tasks")
    def tasks_list(
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
        limit: int = 50,
    ) -> dict[str, Any]:
        return {
            "jobs": [
                j.to_dict() for j in list_jobs(limit=limit, user_id=str(user["id"]))
            ],
        }

    # -------------------------
    # Memory
    # -------------------------

    @app.post("/memory/recall", response_model=RecallResponse)
    def recall(
        req: RecallRequest,
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
    ) -> RecallResponse:
        try:
            entries = memory.recall(
                req.query,
                top_k=req.top_k,
                kind=req.kind,
                user_id=str(user["id"]),
            )
        except memory.MemoryStoreError as error:
            raise HTTPException(
                503, "Memory recall is temporarily unavailable."
            ) from error
        return RecallResponse(
            query=req.query,
            entries=[e.to_dict() for e in entries],
        )

    @app.post("/memory/remember")
    def remember(
        payload: RememberRequest,
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
    ) -> dict[str, Any]:
        if not payload.approved:
            raise HTTPException(400, "Explicit approval is required.")
        if not payload.text.strip():
            raise HTTPException(400, "Empty text.")
        try:
            entry_id = memory.remember(
                payload.text,
                kind=payload.kind,
                metadata=payload.metadata,
                importance=payload.importance,
                user_id=str(user["id"]),
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except memory.MemoryStoreError as error:
            raise HTTPException(
                503, "Memory store is temporarily unavailable."
            ) from error
        return {"id": entry_id, "ok": True}

    @app.get("/memory")
    def memory_list(
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
        kind: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        try:
            entries = memory.list_memories(
                user_id=str(user["id"]),
                kind=kind,
                limit=limit,
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except memory.MemoryStoreError as error:
            raise HTTPException(
                503, "Memory list is temporarily unavailable."
            ) from error
        return {"entries": [entry.to_dict() for entry in entries]}

    @app.put("/memory/{entry_id}")
    def memory_update(
        entry_id: str,
        payload: MemoryUpdateRequest,
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
    ) -> dict[str, Any]:
        try:
            updated = memory.update_memory(
                entry_id,
                payload.text,
                user_id=str(user["id"]),
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except memory.MemoryStoreError as error:
            raise HTTPException(
                503, "Memory update is temporarily unavailable."
            ) from error
        if not updated:
            raise HTTPException(404, "Memory not found.")
        return {"ok": True}

    @app.delete("/memory/{entry_id}")
    def memory_delete(
        entry_id: str,
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
    ) -> dict[str, Any]:
        try:
            if not memory.forget(entry_id, user_id=str(user["id"])):
                raise HTTPException(404, "Memory not found.")
        except HTTPException:
            raise
        except memory.MemoryStoreError as error:
            raise HTTPException(
                503, "Memory delete is temporarily unavailable."
            ) from error
        return {"ok": True}

    # -------------------------
    # Preferences
    # -------------------------

    @app.get("/preferences")
    def prefs_get(
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
    ) -> dict[str, Any]:
        try:
            return memory.get_preferences(user_id=str(user["id"]))
        except memory.MemoryStoreError as error:
            raise HTTPException(
                503, "Preferences read is temporarily unavailable."
            ) from error

    @app.post("/preferences")
    def prefs_update(
        update: PreferenceUpdate,
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
    ) -> dict[str, Any]:
        try:
            prefs = memory.get_preferences(user_id=str(user["id"]))
            for k, v in update.dict(exclude_none=True).items():
                prefs = memory.update_preference(k, v, user_id=str(user["id"]))
            return prefs
        except Exception as error:
            raise HTTPException(
                503, "Preferences update is temporarily unavailable."
            ) from error

    # -------------------------
    # TTS (returns base64 mp3)
    # -------------------------

    @app.post("/tts", response_model=TTSResponse)
    def tts(
        req: TTSRequest,
        user: Annotated[dict[str, Any], Depends(_authenticated_user)],
    ) -> TTSResponse:
        text = (req.text or "").strip()
        if not text:
            raise HTTPException(400, "Empty text.")
        audio_bytes, mime = _synthesise_speech(text, req.language)
        return TTSResponse(
            audio_base64=base64.b64encode(audio_bytes).decode("ascii"),
            mime=mime,
        )


# ---------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------


def _memory_backend_name() -> str:
    """Report the configured persistent-memory provider without probing it."""
    return (
        "supabase"
        if os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_SECRET_KEY")
        else "unavailable"
    )


def _transcribe(audio_bytes: bytes) -> str:
    """Best-effort Whisper transcription. Falls back to a no-op stub
    with a clear message so the endpoint stays usable when Whisper
    or ffmpeg isn't installed. Audio is decoded in memory."""
    try:
        import numpy as np
        import whisper  # type: ignore

        decoded = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-i",
                "pipe:0",
                "-f",
                "s16le",
                "-ac",
                "1",
                "-acodec",
                "pcm_s16le",
                "-ar",
                "16000",
                "pipe:1",
            ],
            input=audio_bytes,
            capture_output=True,
            check=True,
        )
        samples = (
            np.frombuffer(decoded.stdout, dtype=np.int16).astype(np.float32) / 32768.0
        )
        if samples.size == 0:
            return "(transcription unavailable: audio stream was empty)"
        model = whisper.load_model("base")
        result = model.transcribe(samples, fp16=False)
        return (result.get("text") or "").strip()
    except (
        ImportError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ) as e:
        return f"(transcription unavailable: {e})"


def _synthesise_speech(text: str, language: str = "English"):
    """Return (bytes, mime). Tries edge-tts first, then gTTS, then
    pyttsx3 (writes a wav)."""
    # edge-tts (offline-friendly once installed, online-required at runtime)
    try:
        import asyncio

        import edge_tts  # type: ignore

        async def _go():
            voice_map = {
                "english": "en-US-AriaNeural",
                "hindi": "hi-IN-SwaraNeural",
                "telugu": "te-IN-MohanNeural",
                "tamil": "ta-IN-ValluvarNeural",
                "spanish": "es-ES-ElviraNeural",
                "french": "fr-FR-DeniseNeural",
                "german": "de-DE-KatjaNeural",
            }
            voice = voice_map.get(language.lower(), "en-US-AriaNeural")
            communicate = edge_tts.Communicate(text, voice=voice)
            buf = io.BytesIO()
            async for chunk in communicate.stream():
                if chunk.get("type") == "audio":
                    buf.write(chunk["data"])
            return buf.getvalue()

        data = asyncio.run(_go())
        if data:
            return data, "audio/mpeg"
    except (ImportError, OSError, RuntimeError, TypeError, ValueError):
        pass

    # gTTS fallback
    try:
        from gtts import gTTS  # type: ignore

        from languages import get_gtts_code

        code = get_gtts_code(language) or "en"
        buf = io.BytesIO()
        gTTS(text=text, lang=code).write_to_fp(buf)
        return buf.getvalue(), "audio/mpeg"
    except (ImportError, OSError, RuntimeError, TypeError, ValueError):
        pass

    # pyttsx3 wav fallback
    try:
        import pyttsx3  # type: ignore

        engine = pyttsx3.init()
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            tmp_path = tf.name
        engine.save_to_file(text, tmp_path)
        engine.runAndWait()
        with open(tmp_path, "rb") as f:
            data = f.read()
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        return data, "audio/wav"
    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as e:
        raise HTTPException(500, f"TTS unavailable: {e}")


# ---------------------------------------------------------------
# ASGI app
# ---------------------------------------------------------------

app = create_app()
