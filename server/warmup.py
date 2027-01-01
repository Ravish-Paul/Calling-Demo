"""Process-wide warm-up so a phone call hears the greeting right after pickup.

Without warm-up a new Pipecat session spends ~1.1 s getting ready after Plivo's
media stream starts: loading the Silero VAD and Smart Turn ONNX models (~0.25 s)
and opening the Plivo STT and TTS WebSockets (~0.5-0.8 s). The helpers here keep
those ready ahead of the next call:

- The ONNX inference sessions are loaded once and shared by every session's
  analyzer instances (the per-session model state stays per instance).
- :class:`WarmSocketPool` keeps one authenticated Plivo STT WebSocket (kept alive
  with ``KeepAlive`` messages) and one Plivo TTS WebSocket open. A new session
  attaches to them instead of dialing Plivo again, and a fresh one is opened in
  the background for the call after that.

If a warm connection is missing or stale, sessions fall back to their normal
connect path. ``StablePlivoTTSService`` (after a barge-in) and
``WarmPlivoSTTService`` (``server/bot.py``) take connections from the pool.
"""

import asyncio
import json
import threading
from typing import Any

from loguru import logger
from pipecat.audio.turn.smart_turn.base_smart_turn import BaseSmartTurn
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroOnnxModel, SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADAnalyzer, VADParams
from pipecat.services.websocket_service import (
    WS_SEND_TIMEOUT,
    _BoundedConnection,
)
from websockets.asyncio.client import ClientConnection
from websockets.asyncio.client import connect as websocket_connect
from websockets.protocol import State

_WS_CLOSE_TIMEOUT = 2.0
# Plivo closes an STT stream after about 10 s without audio or a message.
_KEEPALIVE_INTERVAL = 2.0
_CONNECT_RETRY_DELAY = 5.0


class _ModelCache:
    """Loads the ONNX sessions once and hands them to analyzer instances."""

    def __init__(self):
        self._lock = threading.Lock()
        self._silero_session: Any = None
        self._smart_turn_session: Any = None

    def preload(self) -> None:
        """Load both ONNX sessions (blocking; call off the event loop)."""
        self.silero_session()
        self.smart_turn_session()

    def silero_session(self):
        with self._lock:
            if self._silero_session is None:
                # A reference analyzer resolves the bundled model path for us; only
                # its inference session is kept, state is created per analyzer.
                self._silero_session = SileroVADAnalyzer()._model.session
                logger.debug("Preloaded Silero VAD model")
            return self._silero_session

    def smart_turn_session(self):
        with self._lock:
            if self._smart_turn_session is None:
                self._smart_turn_session = LocalSmartTurnAnalyzerV3()._session
                logger.debug("Preloaded Smart Turn model")
            return self._smart_turn_session


_models = _ModelCache()


def preload_models() -> None:
    """Load the Silero VAD and Smart Turn ONNX models once for the process."""
    _models.preload()


class PreloadedSileroVADAnalyzer(SileroVADAnalyzer):
    """Silero VAD analyzer that reuses the process-wide ONNX session."""

    def __init__(self, *, sample_rate: int | None = None, params: VADParams | None = None):
        """Initialize the analyzer with a fresh model state.

        Args:
            sample_rate: Audio sample rate (8000 or 16000 Hz). If None, set later.
            params: VAD parameters.
        """
        VADAnalyzer.__init__(self, sample_rate=sample_rate, params=params)
        model = SileroOnnxModel.__new__(SileroOnnxModel)
        model.session = _models.silero_session()
        model.sample_rates = [8000, 16000]
        model.reset_states()
        self._model = model
        self._windows_since_reset = 0
        self._low_confidence_windows = 0


class PreloadedSmartTurnAnalyzer(LocalSmartTurnAnalyzerV3):
    """Local Smart Turn analyzer that reuses the process-wide ONNX session."""

    def __init__(
        self,
        *,
        smart_turn_model_path: str | None = None,
        cpu_count: int = 1,
        **kwargs: Any,
    ):
        """Initialize the analyzer with the shared session.

        Args:
            smart_turn_model_path: Custom ONNX model path. Uses the bundled model when None.
            cpu_count: CPU threads for a custom model session.
            **kwargs: Passed to :class:`BaseSmartTurn`.
        """
        if smart_turn_model_path is not None:
            super().__init__(
                smart_turn_model_path=smart_turn_model_path, cpu_count=cpu_count, **kwargs
            )
            return
        BaseSmartTurn.__init__(self, **kwargs)
        self._log_data = False
        self._resampler = None
        self._session = _models.smart_turn_session()

    def _predict_endpoint(self, audio_array: Any) -> dict[str, Any]:
        result = super()._predict_endpoint(audio_array)
        logger.debug(
            f"Smart Turn: {'complete' if result['prediction'] == 1 else 'incomplete'} "
            f"(probability={result['probability']:.3f}, "
            f"audio={len(audio_array) / 16000:.2f}s)"
        )
        return result


class WarmSocketPool:
    """Keeps an authenticated Plivo STT and TTS WebSocket ready for the next call."""

    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._maintain_task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._stt_targets: dict[str, dict[str, str]] = {}
        self._stt_ws: dict[str, ClientConnection] = {}
        self._stt_connecting: set[str] = set()
        self._stt_retry_at: dict[str, float] = {}
        self._tts_target: tuple[str, dict[str, str]] | None = None
        self._tts_ws: ClientConnection | None = None
        self._tts_connecting = False
        self._tts_retry_at = 0.0
        self._tts_backoff = _CONNECT_RETRY_DELAY
        self._last_keepalive = 0.0
        self._models_started = False

    # -- lifecycle -----------------------------------------------------------

    def ensure_started(
        self,
        stt_url: str,
        stt_headers: dict[str, str],
        tts_url: str,
        tts_headers: dict[str, str],
    ) -> None:
        """Register the current targets and start warming (idempotent).

        Call with the event loop of the server running. If the loop changed
        (e.g. a new process/test loop), the pool starts fresh on that loop.
        """
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._maintain_task = None
            self._tasks = set()
            self._stt_targets = {}
            self._stt_ws = {}
            self._stt_connecting = set()
            self._stt_retry_at = {}
            self._tts_target = None
            self._tts_ws = None
            self._tts_connecting = False
            self._tts_retry_at = 0.0
            self._last_keepalive = 0.0
            self._models_started = False

        self._stt_targets[stt_url] = stt_headers
        self._tts_target = (tts_url, tts_headers)

        if not self._models_started:
            self._models_started = True
            self._spawn(self._preload_models())
        if self._maintain_task is None or self._maintain_task.done():
            self._maintain_task = loop.create_task(self._maintain(), name="plivo-warm-pool")

    async def stop(self) -> None:
        """Cancel warming and close idle pooled connections."""
        if self._maintain_task is not None:
            self._maintain_task.cancel()
            self._maintain_task = None
        for task in list(self._tasks):
            task.cancel()
        sockets = list(self._stt_ws.values())
        self._stt_ws.clear()
        self._stt_targets.clear()
        if self._tts_ws is not None:
            sockets.append(self._tts_ws)
            self._tts_ws = None
        self._tts_target = None
        for ws in sockets:
            try:
                await asyncio.wait_for(ws.close(), timeout=1.0)
            except Exception:
                pass

    def _spawn(self, coro) -> None:
        loop = asyncio.get_running_loop()
        task = loop.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _preload_models(self) -> None:
        try:
            await asyncio.to_thread(_models.preload)
        except Exception as e:
            logger.warning(f"Model preload failed: {e}")

    # -- background maintenance ---------------------------------------------

    async def _maintain(self) -> None:
        while True:
            try:
                self._drop_dead()
                for url in list(self._stt_targets):
                    self._spawn_stt(url)
                self._spawn_tts()
                await self._keepalive_stt()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"Warm pool maintenance error: {e}")
            await asyncio.sleep(1.0)

    def _drop_dead(self) -> None:
        for url, ws in list(self._stt_ws.items()):
            if ws.state is not State.OPEN:
                logger.debug("Warm Plivo STT connection closed while idle")
                self._stt_ws.pop(url, None)
        if self._tts_ws is not None and self._tts_ws.state is not State.OPEN:
            logger.debug("Warm Plivo TTS connection closed while idle")
            self._tts_ws = None

    async def _keepalive_stt(self) -> None:
        now = asyncio.get_running_loop().time()
        if now - self._last_keepalive < _KEEPALIVE_INTERVAL:
            return
        self._last_keepalive = now
        for url, ws in list(self._stt_ws.items()):
            if ws.state is not State.OPEN:
                continue
            try:
                await asyncio.wait_for(ws.send(json.dumps({"type": "KeepAlive"})), timeout=2.0)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"Warm Plivo STT keepalive failed: {e}")
                self._stt_ws.pop(url, None)
                self._spawn(self._close_quietly(ws))

    async def _close_quietly(self, ws: ClientConnection) -> None:
        try:
            await ws.close()
        except Exception:
            pass

    async def _open_ws(self, url: str, headers: dict[str, str]) -> ClientConnection:
        # Same connection class and timeouts as WebsocketService._websocket_connect,
        # so a stalled send to Plivo drops the connection instead of hanging.
        ws = await websocket_connect(
            url,
            additional_headers=headers,
            close_timeout=_WS_CLOSE_TIMEOUT,
            create_connection=_BoundedConnection,
        )
        if isinstance(ws, _BoundedConnection):
            ws.send_timeout = WS_SEND_TIMEOUT
        return ws

    def _on_loop(self) -> bool:
        """Whether this pool is running on the calling event loop."""
        try:
            return self._loop is asyncio.get_running_loop()
        except RuntimeError:
            return False

    # -- STT connections -----------------------------------------------------

    def _spawn_stt(self, url: str) -> None:
        if (
            url in self._stt_ws
            or url in self._stt_connecting
            or url not in self._stt_targets
            or self._loop is None
        ):
            return
        if self._loop.time() < self._stt_retry_at.get(url, 0.0):
            return
        self._stt_connecting.add(url)
        self._spawn(self._connect_stt(url, self._stt_targets[url]))

    async def _connect_stt(self, url: str, headers: dict[str, str]) -> None:
        try:
            ws = await self._open_ws(url, headers)
            if url not in self._stt_targets or self._loop is None:
                await self._close_quietly(ws)
                return
            self._stt_ws[url] = ws
            self._stt_retry_at.pop(url, None)
            logger.debug("Warm Plivo STT connection ready")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"Warm Plivo STT connection failed: {e}")
            if self._loop is not None:
                self._stt_retry_at[url] = self._loop.time() + _CONNECT_RETRY_DELAY
        finally:
            self._stt_connecting.discard(url)

    def take_stt(self, url: str) -> ClientConnection | None:
        """Return a ready STT WebSocket for ``url`` (or None) and warm the next one."""
        if not self._on_loop():
            return None
        ws = self._stt_ws.pop(url, None)
        if ws is None:
            return None
        if ws.state is not State.OPEN:
            self._spawn(self._close_quietly(ws))
            self._spawn_stt(url)
            return None
        logger.debug("Using pre-warmed Plivo STT connection")
        self._spawn_stt(url)
        return ws

    def remember_stt(self, url: str, headers: dict[str, str]) -> None:
        """Start warming ``url`` for the next call after a live connect."""
        if not self._on_loop():
            return
        self._stt_targets[url] = headers
        self._spawn_stt(url)

    # -- TTS connections -----------------------------------------------------

    def _spawn_tts(self) -> None:
        if self._tts_connecting or self._tts_ws is not None or self._tts_target is None:
            return
        if self._loop is None or self._loop.time() < self._tts_retry_at:
            return
        self._tts_connecting = True
        url, headers = self._tts_target
        self._spawn(self._connect_tts(url, headers))

    async def _connect_tts(self, url: str, headers: dict[str, str]) -> None:
        try:
            ws = await self._open_ws(url, headers)
            if self._tts_target is None or self._tts_ws is not None:
                await self._close_quietly(ws)
                return
            self._tts_ws = ws
            self._tts_backoff = _CONNECT_RETRY_DELAY
            logger.debug("Warm Plivo TTS connection ready")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"Warm Plivo TTS connection failed: {e}")
            if self._loop is not None:
                self._tts_retry_at = self._loop.time() + self._tts_backoff
                self._tts_backoff = min(self._tts_backoff * 2, 30.0)
        finally:
            self._tts_connecting = False

    def take_tts(self, url: str, headers: dict[str, str]) -> ClientConnection | None:
        """Return a ready TTS WebSocket (or None) and warm the next one."""
        if not self._on_loop():
            return None
        self._tts_target = (url, headers)
        ws = self._tts_ws
        self._tts_ws = None
        if ws is None:
            self._spawn_tts()
            return None
        if ws.state is not State.OPEN:
            self._spawn(self._close_quietly(ws))
            self._spawn_tts()
            return None
        logger.debug("Using pre-warmed Plivo TTS connection")
        self._spawn_tts()
        return ws

    def remember_tts(self, url: str, headers: dict[str, str]) -> None:
        """Start warming a TTS connection for the next call after a live connect."""
        if not self._on_loop():
            return
        self._tts_target = (url, headers)
        self._spawn_tts()


warm_pool = WarmSocketPool()
