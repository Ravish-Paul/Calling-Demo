#
# Copyright (c) 2024-2026, Daily
#
# SPDX-License-Identifier: BSD 2-Clause License
#

"""Plivo (Mayna) speech-to-text service for Pipecat.

Pipecat ships a Plivo text-to-speech service but no Plivo speech-to-text service.
This module implements the Plivo Speech-to-Text Realtime WebSocket API (model
``mayna-v1``) as a Pipecat :class:`~pipecat.services.stt_service.WebsocketSTTService`,
so one Plivo account can power both STT and TTS.

API reference: https://www.plivo.com/docs/models/speech-to-text/api/realtime
"""

import base64
import json
import urllib.parse
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any, cast

from loguru import logger
from pipecat.frames.frames import (
    Frame,
    InterimTranscriptionFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessorSetup
from pipecat.services.settings import STTSettings
from pipecat.services.stt_latency import DEFAULT_TTFS_P99
from pipecat.services.stt_service import WebsocketSTTService
from pipecat.transcriptions.language import Language
from pipecat.utils.time import time_now_iso8601
from pipecat.utils.types import NOT_GIVEN, NotGiven, is_given
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.protocol import State

# Language codes accepted by Plivo Mayna.
# https://www.plivo.com/docs/models/speech-to-text/overview#languages
_PLIVO_LANGUAGES = frozenset(
    {"en", "hi", "bn", "ta", "te", "mr", "gu", "kn", "ml", "pa", "or", "as", "ne", "es"}
)

# The API accepts audio frames of 20 to 100 ms.
_MAX_FRAME_MS = 100


def _csv_values(value: Any) -> list[str]:
    """Normalize a comma-separated string or list into a list of non-empty strings."""
    if not is_given(value) or value is None:
        return []
    items = value.split(",") if isinstance(value, str) else list(value)
    return [str(item).strip() for item in items if str(item).strip()]


@dataclass
class PlivoSTTSettings(STTSettings):
    """Runtime-updatable settings for :class:`PlivoSTTService`.

    All fields are sent as query parameters when the WebSocket connection opens, so
    changing any of them reconnects the stream.

    Parameters:
        model: Plivo STT model. Defaults to ``"mayna-v1"``.
        language: Language code, or ``"multi"`` for code-switching. Defaults to ``"hi"``.
        mayna_languages: Up to 4 language codes used with ``language="multi"``,
            as a list or comma-separated string, e.g. ``["hi", "en"]`` or ``"hi,en"``.
            Required when ``language="multi"``.
        keyterm: Key terms to boost (str or list of str), for names of people,
            products and places.
        endpointing: Milliseconds of silence that end a phrase (rounded by Plivo to
            96/128/160/192), or ``False`` to disable server-side endpointing.
            Defaults to the server's 192 ms.
        interim_results: Emit partial transcripts while the user speaks. Defaults to
            ``True``; Pipecat uses them for early turn detection.
        utterance_end_ms: 1000-5000 ms after the last word to emit ``UtteranceEnd``.
            Requires ``interim_results=True``.
        vad_events: Ask the server to send ``SpeechStarted``/``SpeechStopped`` events.
            Defaults to ``False``; Pipecat's own VAD drives turn taking.
        punct_hold: Plivo punctuation hold mode: ``0`` sends closing punctuation with
            each final transcript; ``1``/``2`` send it as a separate short final.
            Defaults to ``0``, which is cleaner for Pipecat's transcript aggregation.
    """

    mayna_languages: list[str] | str | None | NotGiven = field(
        default_factory=lambda: NOT_GIVEN
    )
    keyterm: list[str] | str | None | NotGiven = field(default_factory=lambda: NOT_GIVEN)
    endpointing: int | bool | None | NotGiven = field(default_factory=lambda: NOT_GIVEN)
    interim_results: bool | NotGiven = field(default_factory=lambda: NOT_GIVEN)
    utterance_end_ms: int | None | NotGiven = field(default_factory=lambda: NOT_GIVEN)
    vad_events: bool | NotGiven = field(default_factory=lambda: NOT_GIVEN)
    punct_hold: int | NotGiven = field(default_factory=lambda: NOT_GIVEN)


class PlivoSTTService(WebsocketSTTService):
    """Plivo Mayna speech-to-text service using the Realtime WebSocket API.

    Streams raw 16-bit mono PCM audio to
    ``wss://api.plivo.com/v1/Account/{auth_id}/STT/Realtime/`` and emits Pipecat
    interim and final transcription frames. The connection is authenticated with HTTP
    Basic auth (``auth_id``/``auth_token``) and kept open with ``KeepAlive`` messages
    while no audio is flowing.
    """

    Settings = PlivoSTTSettings

    @property
    def _plivo_settings(self) -> Settings:
        """Current settings, typed as :class:`PlivoSTTSettings`."""
        return cast(PlivoSTTSettings, self._settings)

    def __init__(
        self,
        *,
        auth_id: str,
        auth_token: str,
        base_url: str = "wss://api.plivo.com",
        sample_rate: int | None = None,
        settings: Settings | None = None,
        ttfs_p99_latency: float | None = None,
        **kwargs,
    ):
        """Initialize the Plivo STT service.

        Args:
            auth_id: Plivo Auth ID.
            auth_token: Plivo Auth Token.
            base_url: Base URL of the Plivo API. Defaults to ``wss://api.plivo.com``.
            sample_rate: Sample rate of the audio sent to Plivo. Supported by Plivo
                from 4000 to 192000 Hz. If ``None``, uses the pipeline input rate
                (Pipecat resamples the audio when the rates differ).
            settings: Runtime-updatable settings. See :class:`PlivoSTTSettings`.
            ttfs_p99_latency: P99 latency from speech end to final transcript in
                seconds. Defaults to ``DEFAULT_TTFS_P99``.
            **kwargs: Additional arguments passed to the parent service.
        """
        if not auth_id or not auth_token:
            raise ValueError("PlivoSTTService requires both auth_id and auth_token")

        default_settings = self.Settings(
            model="mayna-v1",
            language="hi",
            mayna_languages=["hi", "en"],
            keyterm=None,
            endpointing=None,
            interim_results=True,
            utterance_end_ms=None,
            vad_events=False,
            punct_hold=0,
        )
        if settings is not None:
            default_settings.apply_update(settings)

        super().__init__(
            sample_rate=sample_rate,
            ttfs_p99_latency=ttfs_p99_latency
            if ttfs_p99_latency is not None
            else DEFAULT_TTFS_P99,
            # Plivo closes a stream after about 10 s without audio or a message.
            # A KeepAlive message holds it open and pauses billing.
            keepalive_timeout=3.0,
            keepalive_interval=1.0,
            settings=default_settings,
            **kwargs,
        )

        self._url = f"{base_url.rstrip('/')}/v1/Account/{auth_id}/STT/Realtime/"
        credentials = base64.b64encode(f"{auth_id}:{auth_token}".encode()).decode()
        self._headers = {"Authorization": f"Basic {credentials}"}
        self._receive_task = None

        if self._language_code() == "multi" and not _csv_values(
            self._plivo_settings.mayna_languages
        ):
            raise ValueError(
                "PlivoSTTService requires mayna_languages (e.g. 'hi,en') when language is 'multi'"
            )

    def can_generate_metrics(self) -> bool:
        """Check if this service supports metrics generation."""
        return True

    def language_to_service_language(self, language: Language) -> str | None:
        """Convert a Pipecat Language to a Plivo language code.

        Plivo expects the base language code (``en``, ``hi``, ...); regional variants
        such as ``en-IN`` are reduced to their base code.

        Args:
            language: The Pipecat Language to convert.

        Returns:
            The Plivo language code, or ``None`` when the language is not supported.
        """
        code = language.value.split("-")[0].lower()
        return code if code in _PLIVO_LANGUAGES else None

    def _language_code(self) -> str:
        """Return the Plivo ``language`` parameter from the current settings."""
        language = self._plivo_settings.language
        if not is_given(language) or language is None:
            return "hi"
        if isinstance(language, Language):
            return self.language_to_service_language(language) or language.value
        code = str(language).strip()
        return code or "hi"

    def _query_params(self, sample_rate: int | None = None) -> list[tuple[str, str]]:
        """Build the Realtime WebSocket query parameters from the current settings.

        Args:
            sample_rate: Audio sample rate for the query. Defaults to :attr:`sample_rate`.
        """
        s = self._plivo_settings
        language = self._language_code()
        interim = bool(s.interim_results) if is_given(s.interim_results) else True
        params: list[tuple[str, str]] = [
            ("model", str(s.model)),
            ("language", language),
            ("encoding", "linear16"),
            ("sample_rate", str(sample_rate or self.sample_rate)),
            ("interim_results", "true" if interim else "false"),
        ]

        if is_given(s.punct_hold) and s.punct_hold is not None:
            params.append(("mayna_punct_hold", str(int(s.punct_hold))))

        if language == "multi":
            params.append(("mayna_languages", ",".join(_csv_values(s.mayna_languages))))

        for term in _csv_values(s.keyterm):
            params.append(("keyterm", term))

        if is_given(s.endpointing) and s.endpointing is not None:
            if isinstance(s.endpointing, bool):
                if not s.endpointing:
                    params.append(("endpointing", "false"))
            else:
                params.append(("endpointing", str(int(s.endpointing))))

        if interim and is_given(s.utterance_end_ms) and s.utterance_end_ms is not None:
            params.append(("utterance_end_ms", str(int(s.utterance_end_ms))))

        if is_given(s.vad_events) and s.vad_events:
            params.append(("vad_events", "true"))

        return params

    async def _update_settings(self, delta: STTSettings) -> dict[str, Any]:
        """Apply a settings delta and reconnect, since all settings are query parameters."""
        changed = await super()._update_settings(delta)
        if not changed:
            return changed
        await self._request_reconnect()
        return changed

    async def setup(self, setup: FrameProcessorSetup):
        """Set up the service and connect to Plivo.

        Args:
            setup: Configuration object containing setup parameters.
        """
        await super().setup(setup)
        await self._connect()

    async def _connect(self):
        """Connect to Plivo and start the receive loop."""
        await super()._connect()
        await self._connect_websocket()
        if not self._receive_task:
            self._receive_task = self.create_task(self._receive_task_handler(self._report_error))

    async def _disconnect(self):
        """Stop the receive loop and close the connection."""
        await super()._disconnect()
        if self._receive_task:
            await self.cancel_task(self._receive_task)
            self._receive_task = None
        await self._disconnect_websocket()

    async def _connect_websocket(self):
        """Open the Plivo Realtime WebSocket connection."""
        try:
            if self._websocket and self._websocket.state is State.OPEN:
                return
            logger.debug(f"{self}: Connecting to Plivo STT")
            query = urllib.parse.urlencode(self._query_params())
            self._websocket = await self._websocket_connect(
                f"{self._url}?{query}",
                additional_headers=self._headers,
            )
            request_id = None
            if self._websocket.response:
                request_id = self._websocket.response.headers.get("api-id")
            logger.debug(f"{self}: Connected to Plivo STT (request_id={request_id})")
            await self._call_event_handler("on_connected")
        except Exception as e:
            self._websocket = None
            error = f"Unable to connect to Plivo STT: {e}"
            if isinstance(e, InvalidStatus) and e.response.body:
                refusal = e.response.body.decode(errors="replace")
                error = (
                    f"Plivo STT refused the connection (HTTP {e.response.status_code}): {refusal}"
                )
            await self.push_error(error_msg=error, exception=e)
            await self._call_event_handler("on_connection_error", error)

    async def _disconnect_websocket(self):
        """Close the Plivo Realtime WebSocket connection."""
        ws = self._websocket
        try:
            if ws and ws.state is State.OPEN:
                logger.debug(f"{self}: Disconnecting from Plivo STT")
                try:
                    await ws.send(json.dumps({"type": "CloseStream"}))
                except ConnectionClosed:
                    pass
            if ws:
                await ws.close()
        except Exception as e:
            await self.push_error(error_msg=f"Error closing Plivo STT websocket: {e}", exception=e)
        finally:
            if self._websocket is ws:
                self._websocket = None
            await self._call_event_handler("on_disconnected")

    def _get_websocket(self):
        """Return the open WebSocket connection."""
        if self._websocket:
            return self._websocket
        raise ConnectionError("Plivo STT websocket is not connected")

    async def _send_keepalive(self, silence: bytes):
        """Send Plivo's KeepAlive message instead of silence, so idle time is not billed."""
        ws = self._websocket
        if ws is None or ws.state is not State.OPEN:
            return
        await ws.send(json.dumps({"type": "KeepAlive"}))

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame | None, None]:
        """Send raw PCM audio to Plivo.

        Args:
            audio: Raw 16-bit mono PCM audio at :attr:`send_sample_rate`.

        Yields:
            Frame: ``None``; transcription results arrive on the receive loop.
        """
        ws = self._websocket
        if ws and ws.state is State.OPEN:
            max_frame_bytes = int(self.sample_rate * _MAX_FRAME_MS / 1000) * 2
            try:
                for offset in range(0, len(audio), max_frame_bytes):
                    await ws.send(audio[offset : offset + max_frame_bytes])
            except Exception as e:
                logger.warning(f"{self}: send failed, connection will reconnect: {e}")
        yield None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        """Process frames, finalizing the current phrase when the user stops speaking.

        Args:
            frame: The frame to process.
            direction: The direction of frame processing.
        """
        await super().process_frame(frame, direction)

        if isinstance(frame, VADUserStoppedSpeakingFrame):
            ws = self._websocket
            if ws and ws.state is State.OPEN:
                self.request_finalize()
                try:
                    await ws.send(json.dumps({"type": "Finalize"}))
                except Exception as e:
                    logger.warning(f"{self}: Finalize send failed: {e}")
                logger.trace(f"{self}: Triggered Finalize on: {frame.name=}, {direction=}")

    async def _receive_messages(self):
        """Receive transcript results and events from Plivo."""
        async for message in self._get_websocket():
            if not isinstance(message, str):
                logger.trace(f"{self}: ignoring binary message ({len(message)} bytes)")
                continue
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                logger.warning(f"{self}: received non-JSON message: {message!r}")
                continue
            try:
                await self._on_message(data)
            except Exception as e:
                await self.push_error(error_msg=f"Error handling Plivo STT message: {e}", exception=e)

    def _frame_language(self, raw_languages: Any) -> Language | None:
        """Resolve the Pipecat Language reported for a transcript, if known."""
        if isinstance(raw_languages, list) and raw_languages:
            code = str(raw_languages[0])
        else:
            code = self._language_code()
            if code == "multi":
                return None
        try:
            return Language(code)
        except ValueError:
            return None

    async def _on_message(self, message: dict[str, Any]):
        """Handle one parsed Plivo STT message."""
        message_type = message.get("type")

        if message_type == "error":
            code = message.get("code")
            detail = message.get("message")
            logger.error(f"{self}: Plivo STT error {code}: {detail}")
            await self.push_error(error_msg=f"Plivo STT error {code}: {detail}")
            return

        if message_type != "Results":
            logger.trace(f"{self}: Plivo STT event {message_type}")
            return

        alternatives = (message.get("channel") or {}).get("alternatives") or []
        if not alternatives:
            return
        alternative = alternatives[0]
        transcript = alternative.get("transcript") or ""
        is_final = bool(message.get("is_final"))
        language = self._frame_language(alternative.get("languages"))

        if is_final:
            from_finalize = bool(message.get("from_finalize"))
            if from_finalize:
                self.confirm_finalize()
            if transcript:
                logger.info(
                    f"{self}: final transcript (from_finalize={from_finalize}): {transcript!r}"
                )
                await self.emit_stt_usage_metrics()
                await self._push_transcription_runs(
                    [(None, transcript)], language=language, result=message
                )
            elif from_finalize:
                # Plivo's endpointing already delivered the text; confirm the
                # finalize so the pipeline can finish the user's turn.
                await self._push_transcription_finalized()
        elif transcript:
            await self.push_frame(
                InterimTranscriptionFrame(
                    transcript,
                    self._user_id,
                    time_now_iso8601(),
                    language,
                    result=message,
                )
            )
