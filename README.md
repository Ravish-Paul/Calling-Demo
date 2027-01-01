# Calling-Agent

A Pipecat AI voice agent built with a cascade speech-to-text → LLM → text-to-speech pipeline.

## Configuration

- **Bot Type**: Web + Phone
- **Transport(s)**: SmallWebRTC (web client) and **Plivo Audio Streaming** (phone inbound/outbound via `/plivo/answer` + `/ws`)
- **Pipeline**: Cascade
  - **STT**: Plivo Mayna (`mayna-v1`, Realtime WebSocket) via `server/plivo_stt.py` — `language=hi` (Hindi by default)
  - **LLM**: Groq (`openai/gpt-oss-120b` by default with `low` reasoning effort — fast, reliable first token) answering in Hindi/Hinglish
  - **TTS**: Plivo Koyal (`koyal-v1`, Realtime WebSocket) — voice Meera `6uWzc4xFj31t4jNJUaED` (Indian Hindi voice that also speaks English words), `language=hi`

> **Note:** Pipecat ships a Plivo TTS service (`PlivoTTSService`) but no Plivo STT service. `server/plivo_stt.py` adds `PlivoSTTService` on top of Pipecat's `WebsocketSTTService`, using Plivo's Speech-to-Text Realtime API so both STT and TTS run over WebSocket with the same `PLIVO_AUTH_ID` / `PLIVO_AUTH_TOKEN`.
>
> **Hindi/Hinglish setup (every stage):**
> - **STT**: Mayna listens in Hindi by default (`language=hi`) and transcribes Hindi in Devanagari (e.g. `नमस्ते। मैं आपका assistant हूँ।`). Set `PLIVO_STT_LANGUAGE=multi` (with `PLIVO_STT_LANGUAGES=hi,en`) to switch to Hindi + English code-switching mode.
> - **LLM**: The system prompt in `server/bot.py` (`SYSTEM_INSTRUCTION`) tells the model to always reply in natural Hinglish — Hindi words in Devanagari, common English words (WhatsApp, assistant, OK) kept as-is, even if the caller says "hello" or speaks English — and to keep spoken answers to one or two sentences. The on-connect greeting (`GREETING_TEXT`) is in Hindi/Hinglish too and is spoken directly through TTS without an LLM round trip. `qwen/qwen3.8-27b` was replaced as the default because on Groq it intermittently returned empty replies or took 6+ seconds; `openai/gpt-oss-120b` with `reasoning_effort=low` was consistently fast (~0.4 s to first token) and reliable in testing. `VoiceGroqLLMService` in `bot.py` sends instruction messages as `user` role (kept so `qwen` still works if selected via `GROQ_MODEL`).
> - **TTS**: The default voice is Meera (`hi`), an Indian voice that speaks Hindi and English words naturally, with `language=hi` for Hindi number/date normalization. Set `PLIVO_VOICE_ID` / `PLIVO_TTS_LANGUAGE` to change the voice or set `PLIVO_TTS_LANGUAGE=auto` to let Koyal detect each sentence's language.

## Environment variables

Set these in `server/.env`:

| Variable | Used for |
| - | - |
| `PLIVO_AUTH_ID` | Plivo phone calls (Audio Streaming) + STT Mayna + TTS Koyal |
| `PLIVO_AUTH_TOKEN` | Plivo phone calls (Audio Streaming) + STT Mayna + TTS Koyal |
| `PLIVO_FROM_NUMBER` | Plivo phone number for inbound/outbound calls (digits without `+`, e.g. `918065495601`) |
| `PUBLIC_HOST` | Public hostname (no scheme) where Plivo reaches this server, e.g. `api.jhuggee.com` (Cloudflare Tunnel) or `abc123.ngrok-free.app`; with `CLOUDFLARE_TUNNEL` set, `run_phone.ps1` uses Cloudflare, otherwise it sets it from the ngrok tunnel |
| `CLOUDFLARE_TUNNEL` | Name of a Cloudflare named tunnel (e.g. `jhuggee-api`) routed to `http://localhost:<port>`; when set with `PUBLIC_HOST`, `run_phone.ps1` uses Cloudflare instead of ngrok |
| `CLOUDFLARE_PROTOCOL` | cloudflared tunnel protocol (optional, default `http2` over TCP). QUIC/UDP connections drop on some networks (`no recent network activity`), cutting mid-call WebSockets |
| `PLIVO_STT_MODEL` | Plivo STT model (optional, default `mayna-v1`) |
| `PLIVO_STT_LANGUAGE` | Plivo STT language (optional, default `hi`; set `multi` for code-switching) |
| `PLIVO_STT_LANGUAGES` | Languages for `language=multi` (optional, default `hi,en`) |
| `PLIVO_STT_KEYTERMS` | Comma-separated key terms to boost (optional) |
| `PLIVO_TTS_MODEL` | Plivo TTS model (optional, default `koyal-v1`) |
| `PLIVO_VOICE_ID` | Plivo TTS voice (optional, default `6uWzc4xFj31t4jNJUaED` — Meera, Indian Hindi female voice; also Ritika `Hiqcy02wuf8a4sCMcdNO`, Aman `OmziUEKO4d83QuGMo3bP`, Ishaan `nzWUWk5ShuIYGSosxESk`) |
| `PLIVO_TTS_LANGUAGE` | Plivo TTS language (optional, default `hi`; set `auto` to detect the language of each sentence) |
| `PLIVO_TTS_SAMPLE_RATE` | Sample rate requested from Koyal for synthesis (optional, default `16000`; keep `16000` — see "Koyal sample rate" note below; the bot resamples to Plivo's 8 kHz output) |
| `GROQ_API_KEY` | Groq LLM |
| `GROQ_MODEL` | Groq model (optional, default `openai/gpt-oss-120b`) |
| `GROQ_REASONING_EFFORT` | Reasoning effort for reasoning models (`low` keeps answers fast; default `low` when the model name contains `gpt-oss`, otherwise unset) |
| `GROQ_FALLBACK_MODELS` | Comma-separated Groq models tried, in order, when the primary model fails/rate-limits (optional, default `openai/gpt-oss-20b`; `none` disables) |
| `GROQ_MODEL_COOLDOWN_SECS` | Seconds a failed Groq model is skipped before retrying it (optional, default `60`) |
| `SMART_TURN_STOP_SECS` | Maximum silence (seconds after VAD stop) Smart Turn waits for a finished sentence before ending the caller's turn anyway (optional, default `0.45`; Pipecat's default is `3`) |
| `SMART_TURN_PRE_SPEECH_MS` | Audio kept before speech starts for Smart Turn analysis (optional, default `300`) |
| `INTERRUPT_MIN_WORDS` | While the bot is speaking, minimum words in a final transcript to interrupt it (optional, default `2`, so a one-word backchannel like "हम्म"/"हाँ" doesn't cut the bot; VAD still interrupts on audible speech immediately) |
| `AUDIO_PREBUFFER_MS` | Base milliseconds of TTS audio buffered before playback starts on Plivo to absorb jitter/choppy voice (optional, default `350`; auto-raises up to +450 ms if playback cushion gets thin; `0` disables) |
| `PLIVO_STREAM_RECONNECTS` | If Plivo's media WebSocket drops mid-call, how many times to redirect the call back into a fresh audio stream before apologising and ending it (optional, default `2`; `0` disables) |
| `PLIVO_STREAM_RESUME_WAIT_SECS` | Seconds Plivo plays hold before fetching the reconnect `<Redirect>` (optional, default `8`; gives a dropped ngrok tunnel time to reconnect; `0` = no wait) |

Docs: [Plivo STT Realtime](https://www.plivo.com/docs/models/speech-to-text/api/realtime) · [Plivo TTS Realtime](https://www.plivo.com/docs/models/text-to-speech/api/realtime)

## Setup

### Server

1. **Navigate to server directory**:

   ```bash
   cd server
   ```

2. **Install dependencies**:

   ```bash
   uv sync
   ```

3. **Configure environment variables**:

   ```bash
   cp .env.example .env
   # Edit .env and add your API keys
   ```

4. **Run the bot**:

   ```bash
   uv run bot.py
   ```

   The runner serves every transport; the caller selects which one (a web/mobile
   client picks its transport when it connects; a telephony provider connects to
   `/ws`). To talk to the bot locally, open http://localhost:7860/client. It runs
   over SmallWebRTC, a dev dependency that the Docker image (`uv sync --no-dev`)
   leaves out.

   > **Note (this machine):** Windows has reserved TCP ports 7826–7925, so the
   > default port 7860 cannot be bound. Run on port 8000 instead and open
   > http://localhost:8000/client:
   >
   > ```bash
   > uv run bot.py --port 8000
   > ```

## Phone calls (inbound + outbound)

Phone calls use **Plivo Audio Streaming** (`/plivo/answer` → `/ws`), and Plivo also provides
Mayna STT and Koyal TTS. Plivo streams the call's audio as µ-law 8 kHz over a WebSocket to this
bot, and the bot greets phone callers in Hindi/Hinglish just like web clients.

- **Inbound**: someone dials the Plivo number attached to the `Calling-Agent` Plivo application →
  Plivo fetches `https://<PUBLIC_HOST>/plivo/answer` (`bot.py`) → Plivo XML
  `<Stream bidirectional="true" keepCallAlive="true" contentType="audio/x-mulaw;rate=8000">wss://<PUBLIC_HOST>/ws</Stream>`
  → Plivo opens `/ws` → bot answers in Hindi/Hinglish.
- **Outbound**: `plivo_call.py` calls Plivo's REST API and passes
  `answer_url=https://<PUBLIC_HOST>/plivo/answer` → when the person answers, their call is
  streamed to `/ws` → bot greets and talks.

Because Plivo must reach this machine from the internet, the bot needs a public HTTPS/WSS
host. `run_phone.ps1` uses the Cloudflare named tunnel when `PUBLIC_HOST` and
`CLOUDFLARE_TUNNEL` are set in `.env` (reusing a running `cloudflared`, otherwise starting
`cloudflared tunnel --protocol http2 run --url http://localhost:<Port> <name>`; if an old
QUIC-protocol cloudflared is running, it is replaced with an HTTP/2 one). HTTP/2 runs over TCP
and avoids the QUIC/UDP `no recent network activity` drops that cut live calls. Without
Cloudflare settings it falls back to starting an `ngrok` tunnel on port 8000 and setting
`PUBLIC_HOST`. It then syncs the `Calling-Agent` Plivo application's Answer/Hangup URLs
(`/plivo/answer`, `/plivo/hangup`) and runs the bot.

### First-time setup (from `server/`)

1. Confirm `PLIVO_AUTH_ID`, `PLIVO_AUTH_TOKEN` and `PLIVO_FROM_NUMBER` in `.env` (current
   number `918065495601`, i.e. `+91 8065495601`). For Cloudflare, set `PUBLIC_HOST=api.jhuggee.com` and
   `CLOUDFLARE_TUNNEL=jhuggee-api`; for ngrok, leave `PUBLIC_HOST` commented out —
   `run_phone.ps1` sets it.
2. Start phone mode and keep the terminal open:

   ```powershell
   .\run_phone.ps1
   ```

   It prints the public URL, the Plivo inbound Answer URL and the web client URL. It reuses a
   running `cloudflared` (or `ngrok` in ngrok mode) tunnel for port 8000 and syncs the
   `Calling-Agent` Plivo application (`uv run plivo_setup.py --sync`).
3. If the number was changed, point the new Plivo number at the `Calling-Agent` application
   **once** (in a second terminal):

   ```powershell
   uv run plivo_setup.py --status              # show number's app + apps (read-only)
   uv run plivo_setup.py --point +91918065495601
   # undo: uv run plivo_setup.py --restore <old_app_id> --number 918065495601
   ```

4. **Inbound test**: call the Plivo number from any phone; the bot answers and greets in
   Hinglish.
5. **Outbound test** (from a second terminal, while `run_phone.ps1` is running):

   ```powershell
   uv run plivo_call.py +91XXXXXXXXXX             # calls from PLIVO_FROM_NUMBER
   uv run plivo_call.py +91XXXXXXXXXX --from 918065495601
   ```

   Outbound calls pass `answer_url` per call. Each call uses Plivo balance and normal call
   rates. If `PUBLIC_HOST` isn't set, `plivo_call.py` auto-detects the https tunnel of the local
   ngrok agent (`http://127.0.0.1:4040`), so it works from any terminal while `run_phone.ps1` is
   running. Use `uv run plivo_call.py +91XXXXXXXXXX --dry-run` to check the caller ID and answer
   URL without placing a call. The script refuses to call the bot's own number from itself.

### Good to know

- **Inbound dialing format (India)**: dial `+918065495601`. If the carrier announcement says the
  number is invalid/unreachable, check the dialing format first — the bot's `/plivo/answer`
  webhook logs every call Plivo sends to it (`Plivo answer webhook: ...`), and if that line never
  appears the call never reached the bot. Confirm the number is still on the `Calling-Agent` app
  with `uv run plivo_setup.py --status`.

- **Call drop root cause: ngrok tunnel session reset, not the bot.** Dec 31 calls par
  Plivo CDR me stream `"WSS Server Disconnected"` aata tha aur call `4010` / `7014` se end hoti
  thi. Ngrok agent log (`%TEMP%\opencode\ngrok_phone.log`) me usi waqt `session closed, starting
  reconnect loop ... wsasend/wsarecv: An existing connection was forcibly closed by the remote
  host` mila — ngrok ka agent↔edge TCP connection is network par har ~6–10 minute me reset hota
  hai aur ~11 second me wapas judta hai. Us window me Plivo ka media WebSocket toot jaata hai.
  Isliye ngrok par heavy dependence kam karne ke liye:
  - `<Stream keepCallAlive="true">` ke baad Answer XML ab `<Speak>` (English hold message, kyunki
    Plivo XML `<Speak>` me Hindi voice nahi hai) + `<Wait length="PLIVO_STREAM_RESUME_WAIT_SECS"/>`
    (default 8 s, hold music + beep) + `<Redirect method="GET">` deta hai. Wait se tunnel ko
    reconnect ka time milta hai; phir `/plivo/answer?reconnect=N` naya stream (`wss://.../ws?resume=1`)
    kholta hai aur bot resume greeting ("माफ़ कीजिए, आवाज़ थोड़ी देर के लिए कट गई थी...") bolta hai.
    Agar Redirect turant (bina wait) bheja jaaye to tunnel down hone ki wajah se Plivo use fetch
    nahi kar pata aur call `7014 Error Reaching Redirect URL` se cut ho jaati hai.
  - Har call me max `PLIVO_STREAM_RECONNECTS` (default 2) retry; phir English apology + `<Hangup/>`.
  - `<Stream statusCallbackUrl>` Plivo ke `StartStream`/`ClearedAudio`/`StopStream`/`DroppedStream`/
    `DegradedStream` events `/plivo/stream-status` par bhejta hai, jo logs me
    `Plivo stream status: {...}` dikhte hain (`ClearedAudio` hamare barge-in clearAudio ka echo
    hai, benign). Plivo REST API `GET /v1/Account/{aid}/Call/{uuid}/Stream/` ka
    `stream_termination_reason` (`WSS Server Disconnected` vs `Call Hangup`) bhi dekhein.
  - Permanent fix: is flaky network par ngrok tunnel hi bottleneck hai; production ke liye bot ko
    India ke kisi VPS/cloud host (public HTTPS + WSS, no tunnel) par chalayein ya Cloudflare
    Tunnel jaise multi-connection ingress par shift karein. Ngrok agent ke `ngrok.yml` me
    `heartbeat_interval: 3s`, `heartbeat_tolerance: 10s` rakhne se session reset jaldi detect hota
    hai (recovery tez).
- **ngrok region `in` (India) rakhein.** `ngrok.yml` (`%LOCALAPPDATA%\ngrok\ngrok.yml`) me
  `region: in` hona chahiye. `region: us` par audio frames multi-second late/buffered aate hain
  (bot reply se pehle hi call cut, "WSS Server Disconnected") aur call 20–30 s me drop ho jaati
  hai. Region badalne ke baad ngrok restart karein (`run_phone.ps1` phir se chalayein).
- **ngrok free URL changes on every restart.** `run_phone.ps1` re-syncs the `Calling-Agent`
  Plivo app's Answer URL automatically. If you restart ngrok separately, run
  `uv run plivo_setup.py --sync` (uses `PUBLIC_HOST` if set, otherwise the local ngrok tunnel).
- **Call "pick karte hi cut" (Plivo CDR `Error Reaching Answer URL` / `Error Reaching Redirect
  URL`)**: this is the public tunnel being unreachable from Plivo's network, not the bot. On this
  machine cloudflared's QUIC connection repeatedly died with `timeout: no recent network
  activity` (all four edge connections terminated), leaving `api.jhuggee.com` on Cloudflare
  error 1033; when Plivo then fetched `/plivo/answer` (or the fallback `<Redirect>`) it failed
  and hung up the call. Fix applied: run cloudflared with `--protocol http2` (`run_phone.ps1`
  now does this by default). Check with `Invoke-WebRequest https://<PUBLIC_HOST>/plivo/answer`
  (should return 200 XML) and look for `Registered tunnel connection ... protocol=http2` in the
  cloudflared log.
- **Plivo number changed (Dec 31)**: the old promotional number `911409330629` was replaced by
  fixed-line number `918065495601` (`+91 8065495601`). `.env`'s `PLIVO_FROM_NUMBER` and the
  Plivo app URLs are updated; the new number is attached to the `Calling-Agent` Plivo app
  (`16759742280393685`).
- **Production**: deploy this server to a public host (e.g. Pipecat Cloud or an Indian VPS
  close to Plivo for low latency), set `PUBLIC_HOST` to that hostname and run
  `uv run plivo_setup.py --sync` (or pass `--public-host` to `plivo_call.py`). Local ngrok +
  this machine's flaky network to `api.plivo.com` can add latency/drops on real calls.
- **Phone audio quality & barge-in**: `_plivo_transport_params()` in `server/bot.py` sets
  `audio_out_skip_pacing=True` and `audio_out_10ms_chunks=2`. TTS audio is sent to Plivo as
  20 ms frames as soon as Koyal produces it (Plivo queues and plays it in real time, and
  `clearAudio` drops the queue on interruption) instead of pacing 40 ms chunks at 1x over a
  jittery network link, which underran and sounded choppy/cut-up. The VAD is deliberately
  sensitive (`confidence=0.6`, `min_volume=0.4`, `start_secs=0.2`, `stop_secs=0.2`) and both
  the VAD and the final-transcript start strategy (`MinWordsUserTurnStartStrategy`) can interrupt
  (`enable_interruptions=True`), so the caller's first words stop playback (`clearAudio`) in about
  a second. While the bot is speaking the transcript strategy needs `INTERRUPT_MIN_WORDS`
  (default 2) words, so a one-word backchannel like "हम्म" or "हाँ" no longer cuts the bot
  mid-word; a loud single-word barge-in ("रुको", "नहीं") still interrupts immediately through VAD.
- **Groq free-tier limit (100 requests/day per model) aur "bot silent ho gaya" wala
  issue.** Groq ke free plan par har model ke liye sirf 100 requests/din (RPD) milti
  hain (10 RPM, 8K TPM). Ek call me ~5-10 LLM requests lagti hain, isliye kuch calls
  ke baad `openai/gpt-oss-120b` HTTP 429 deta hai: `Rate limit reached ... on
  requests per day (RPD): Limit 100, Used 100`. Ye caller ke greeting interrupt
  karne se related nahi hai: logs me 20:14 call me greeting do baar interrupt hua
  aur bot ne dono baar jawab diya, jabki 20:17:48 call me `hello` ke baad ka jawab
  aa gaya tha aur uske baad ke sawaal par `VoiceGroqLLMService ... Error code: 429`
  aaya aur Pipecat ne sirf `ErrorFrame` push kiya, isliye caller ko silence sunai
  di. Ab `VoiceGroqLLMService` (a) primary model fail/429 hone par
  `GROQ_FALLBACK_MODELS` (default `openai/gpt-oss-20b`; iska apna alag 100 RPD quota
  hai) se jawab deta hai aur failed model ko `GROQ_MODEL_COOLDOWN_SECS` (60 s) tak
  skip karta hai, aur (b) sab models fail hone par ek chhoti Hindi apology bolta
  hai ("माफ़ कीजिए, अभी मेरी तरफ़ से थोड़ी दिक्कत आ रही है...") taaki call kabhi mute
  na ho. Roz 100+ requests ya production ke liye Groq Dev Tier (paid, token-based)
  upgrade karein.
- **"Kavi kavi voice cut" / choppy voice aur "fata hua speaker" jaisi aawaz ka reason:
  Koyal TTS ka sample rate.** Caller ke phone ki mobile data is path me use nahi hoti -
  ye normal PSTN/VoLTE call hai. Bot ka audio path: Plivo Koyal TTS -> ye PC ->
  Cloudflare/ngrok tunnel -> Plivo media server -> caller ka phone. Dec 31 ko seedha
  Plivo TTS Realtime WebSocket probe kiya gaya (wahi Koyal/Meera settings):
  - `sample_rate=24000` par Koyal audio dheere-dheere aur bursts me bhejta hai:
    8-33 s ke Hindi sentences generate hone me 1.1-3.3x real time, beech-beech me
    0.5-2.4 s ke gaps. Jab `audio_out_skip_pacing=True` se frames turant Plivo ko jaate
    hain to Plivo ka playback buffer bich me khaali ho jaata hai -> caller ko aawaz
    beech-beech me tootti/katti hui sunai deti hai.
  - `sample_rate=8000` par streaming sabse smooth aur tez thi (~6.5x real time, max gap
    ~30 ms), lekin Koyal ka 8 kHz output khud kharab downsample hai: sahi low-pass kiye
    hue 24 kHz reference se 2-3.4 kHz speech band me correlation sirf ~0.64 (16 kHz ka
    ~0.97, aur 16 kHz vs 24 kHz ~0.997). Isliye 8 kHz par aawaz harsh/tinny, "fata hua
    speaker" jaisi lagti thi.
  - `sample_rate=16000` quality me 24 kHz ke barabar hai aur streaming ~2-5x real time
    (sirf kabhi-kabhi 1.5-2 s ka stall) - isliye ab `PLIVO_TTS_SAMPLE_RATE` default
    `16000` hai. Synthesis `StablePlivoTTSService` aur `tts_probe` dono me 16 kHz par
    hoti hai, aur pipeline output `PipelineParams(audio_out_sample_rate=8000)` par
    fix hai taaki Pipecat ka sinc stream resampler 16k -> 8k cleanly convert kare aur
    Plivo ko 8 kHz mu-law (20 ms frames) mile. `AudioPrebufferProcessor` har reply ke
    shuru me `AUDIO_PREBUFFER_MS=350` ms audio jama karke phir bhejta hai (TTS 2-5x tez
    stream karta hai, isliye isse ~0.1-0.2 s hi extra lagta hai). Har utterance ke baad
    wo simulated playback cushion (`min_cushion`) log karta hai; cushion 60 ms se neeche
    jaye to agle reply ke liye target +150 ms (max +450 ms) badh jaata hai aur clean
    replies ke baad wapas 350 ms par aa jaata hai.
  - Logs me `AudioPrebufferProcessor ... utterance audio=... arrival_span=... max_gap=...`
    se verify kar sakte hain ki TTS real-time se kitna tez stream kar raha hai
    (`arrival_span` audio duration se kaafi kam hona chahiye). Agar phir bhi aawaz
    tootti hai to logs me `AudioPrebufferProcessor ... max_gap` (bada gap ho to
    TTS/network stall) aur Plivo `DegradedStream`/callback check karein.
  Dhyan dein: VAD jaan-bujh kar sensitive hai, isliye caller ka chhota sound ("हम्म",
  "hello") bhi bot ka audio turant `clearAudio` se kaat deta hai (greeting 0.5 s par
  kataana barge-in hai, underrun nahi). Isliye bot bolte waqt transcript-interrupt ke
  liye kam se kam `INTERRUPT_MIN_WORDS=2` words chahiye, "हम्म"/"हाँ" jaisa backchannel
  bot ko mid-word nahi kaatta; loud "रुको"/"नहीं" VAD se turant interrupt karta hai.
- **Barge-in TTS stability**: `StablePlivoTTSService` in `server/bot.py` opens a fresh Plivo
  TTS WebSocket in the background after every barge-in. Plivo keeps streaming audio of a
  canceled TTS context on the same socket and queues the next context behind it, which used to
  delay the next reply by 1.5-3.5 s and even drop it after Pipecat's 3 s no-audio timeout. With
  a fresh connection the next reply starts ~0.1 s after the LLM finishes again. It also drops
  the interrupted LLM reply's leftover text/end frame after a barge-in, so a stale tail like
  "ऊपर का" is not synthesized as a stray utterance after the caller starts speaking.
- **End-of-turn latency**: Smart Turn decides when the caller has finished speaking, but on real
  8 kHz phone audio it often rates a finished sentence `INCOMPLETE`. Pipecat's `BaseSmartTurn`
  then waits its `stop_secs` of silence (default 3 s!) before forcing `COMPLETE`, which stalled
  replies ~3 s and made callers repeat "hello" (each repeat interrupted the pending reply). The
  bot passes `SmartTurnParams(stop_secs=SMART_TURN_STOP_SECS, pre_speech_ms=...)` so the fallback
  fires ~0.45 s after VAD stop (~0.65 s after speech ends). The bot logs every Smart Turn prediction
  (probability) and caller audio peak/RMS every 3 s plus each final STT transcript, which helps
  diagnose silent calls where audio arrives but VAD/STT hears nothing.
- **Call-start latency**: `server/warmup.py` + `server/bot.py` prepare everything possible before the
  caller speaks. At server startup (and again on each `/plivo/answer` webhook) the Silero VAD and
  Smart Turn ONNX models are preloaded once per process, and the pool keeps one authenticated Plivo
  STT WebSocket (kept alive with `KeepAlive`, since Plivo closes idle STT streams after ~10 s) and
  one Plivo TTS WebSocket open for the next call. A new session attaches to these pre-warmed
  connections (`WarmPlivoSTTService` / `StablePlivoTTSService`) instead of dialing Plivo (~0.5-0.8 s)
  and reloading models (~0.25 s) after the call connects; if a warm socket is missing or stale the
  session falls back to a normal connect, and replacements are opened in the background. The greeting
  is a fixed `TTSSpeakFrame(GREETING_TEXT)` (no LLM first-token wait, ~0.13 s to first audio) and its
  text is added to the LLM context directly. In local testing the first greeting audio starts about
  0.15-0.3 s after the Plivo media stream is ready (previously ~1.7 s), with the rest of Plivo's
  ~1.9 s webhook-to-stream startup outside the bot's control.
- **Security**: the dev endpoints `/plivo/answer`, `/plivo/hangup` and `/ws` are unauthenticated
  by default (carriers don't sign the WebSocket upgrade); for production put auth in front of
  the endpoints or use a controlled deployment.
- **SIP trunking note**: literal SIP trunking (`SIPTransport`/`baresip-python`) has no Windows
  wheels, so it needs Linux/WSL. Plivo Audio Streaming works directly on Windows while the web
  client at `http://localhost:8000/client/` keeps working.
- **Numbers are India numbers**: Plivo outbound/inbound calling is subject to India
  KYC/compliance rules and call rates on your account.

## Testing with evals

This project includes behavioral evals: scripted conversations that drive the bot headless — no live call needed. Starter scenarios live in `server/evals/`; edit them as your bot takes shape and copy them to add more.

The eval tooling is a dev dependency: `uv sync` installs it, and the Docker image, which syncs with `--no-dev`, leaves it out. A deployed bot needs nothing extra: `create_transport()` in `bot.py` builds the eval transport when the harness connects.

From `server/`, run the bot, then drive scenarios against it from a second terminal (the bot stays up across runs):

```bash
uv run bot.py --port 8000
# In another terminal:
uv run pipecat eval run evals/plivo_audio_smoke.yaml -v --bot-url ws://localhost:8000/ws
```

`evals/plivo_audio_smoke.yaml` is a deterministic end-to-end check of the Plivo Mayna STT + Koyal TTS loop: the user's speech is synthesized locally (Kokoro), sent as real audio so the bot's VAD and Plivo STT run, and the bot's spoken reply is transcribed locally (Moonshine) to assert on `text_contains` — no judge LLM needed. The first run downloads the local speech models (Kokoro ~300 MB, Moonshine) under `~/.cache/pipecat`.

`evals/starter_audio.yaml` uses the same local speech models but asserts with `eval:` criteria, which are scored by a judge LLM — a local Ollama by default (`ollama pull gemma4:12b`). The comments in the scenario files cover the schema and how to use an OpenAI judge instead.

## Project Structure

```
Calling-Agent/
├── server/              # Python bot server
│   ├── bot.py           # Main bot implementation + /plivo/answer webhook
│   ├── plivo_stt.py     # Custom Pipecat STT service for Plivo Mayna (WebSocket)
│   ├── plivo_call.py    # Place an outbound phone call (Plivo Audio Streaming)
│   ├── plivo_setup.py   # Point/restore the Plivo number + sync bot app Answer URL
│   ├── run_phone.ps1    # Cloudflare/ngrok tunnel + Plivo app sync + bot (phone mode)
│   ├── evals/           # Behavioral eval scenarios
│   ├── pyproject.toml   # Python dependencies
│   ├── .env.example     # Environment variables template
│   ├── .env             # Your API keys (git-ignored)
│   ├── Dockerfile       # Container image for Pipecat Cloud
│   └── pcc-deploy.toml  # Pipecat Cloud deployment config
├── .gitignore           # Git ignore patterns
└── README.md            # This file
```

## Deploying to Pipecat Cloud

Deploying uses the Pipecat CLI's Pipecat Cloud plugin. Install the CLI with it:

```bash
uv tool install "pipecat-ai[cli]" --with pipecatcloud
```

This project is configured for deployment to Pipecat Cloud. You can learn how to deploy to Pipecat Cloud in the [Pipecat Quickstart Guide](https://docs.pipecat.ai/getting-started/quickstart#step-2-deploy-to-production).

Refer to the [Pipecat Cloud Documentation](https://docs.pipecat.ai/pipecat-cloud/introduction) to learn more about configuring, deploying, and managing your agents in Pipecat Cloud.

## Building with an AI coding agent

This project is ready for Claude Code, Codex, or another coding agent: `AGENTS.md` tells the agent how to extend, run, and test this bot.

### The Context Hub

The **Pipecat Context Hub** is a local index of Pipecat docs, examples, and API source that your agent queries over MCP, so it writes current APIs instead of outdated ones from its training data. `pipecat init` registers its MCP server with the coding agents it finds, unless you passed `--no-context-hub`; if yours isn't set up, run `pipecat context-hub install --no-refresh`. Build the index once, before your first session (a few minutes and about 900 MB):

```bash
pipecat context-hub refresh
```

The MCP server won't start against an empty index, and MCP servers load at session start, so restart a session that was already open. Re-run the same command after you upgrade Pipecat to pick up newer content. For an editor without a CLI, such as Cursor, VS Code, or Zed, `pipecat context-hub install --print-config` prints the config to paste. See the [Pipecat Context Hub docs](https://docs.pipecat.ai/api-reference/context-hub) for the full setup.

### Your first prompt: write a spec, not a wish

Your transport and services are already in place, so describe what the bot should do. A prompt like this gets a working bot on the first pass. Copy it and edit:

```text
Make this bot a voice assistant for my flower shop, Field & Flower, that
takes customer orders.

The bot should be able to:
  - list the available bouquets
  - check if a specific flower is in stock
  - add a flower to the order
  - get a summary of the order
  - set the delivery details
  - place the order
  - end the conversation

When the conversation starts, the bot greets the user with exactly:
"This is Field & Flower, your local flower shop. How can I help you today?"

This is a demo: use a mock backend for the flower data, and "place the
order" only needs to log the order.
```

- **List the capabilities.** Each line becomes a tool the bot can call; vague verbs become vague tools.
- **Quote wording that matters.** If a greeting, name, or phrase must be exact, give it verbatim; otherwise the LLM improvises.
- **Say what's mock and what's real**, so the agent builds the backend you asked for and nothing more.
- **Change services or transports in plain words** ("use a different TTS"); the agent swaps them in the existing bot.

Once the first version works, iterate one feature at a time. The agent checks its own work with the eval harness (see [Testing with evals](#testing-with-evals)), so "run the evals" is a fair ask after any change. It stops and asks for API keys rather than inventing them.

## Learn More

- [Pipecat Documentation](https://docs.pipecat.ai/)
- [Pipecat GitHub](https://github.com/pipecat-ai/pipecat)
- [Pipecat Examples](https://github.com/pipecat-ai/pipecat-examples)
- [Discord Community](https://discord.gg/pipecat)