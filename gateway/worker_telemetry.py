# SPDX-License-Identifier: GPL-3.0-or-later
"""Local worker progress, bounded SSE aggregation and host memory pressure.
Provider reasoning text is written only to an optional local trace; remote snapshots retain counts.
"""
import ctypes
import json
import os
import re
import threading
import time
from pathlib import Path

MAX_OUTPUT = 4 << 20

class WindowsCounters:
    PATHS = {
        "available_ram_mib": r"\Memory\Available MBytes",
        "committed_bytes": r"\Memory\Committed Bytes",
        "commit_limit_bytes": r"\Memory\Commit Limit",
        "pages_input_per_s": r"\Memory\Pages Input/sec",
        "page_reads_per_s": r"\Memory\Page Reads/sec",
        "page_writes_per_s": r"\Memory\Page Writes/sec",
        "pagefile_usage_pct": r"\Paging File(_Total)\% Usage",
    }
    def __init__(self):
        from ctypes import wintypes
        class Value(ctypes.Union):
            _fields_ = [("longValue", ctypes.c_long), ("doubleValue", ctypes.c_double),
                        ("largeValue", ctypes.c_longlong), ("stringValue", ctypes.c_void_p)]
        class Formatted(ctypes.Structure):
            _fields_ = [("status", wintypes.DWORD), ("value", Value)]
        self.Formatted = Formatted
        self.dll = ctypes.WinDLL("pdh")
        self.dll.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        self.dll.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        self.dll.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        self.dll.PdhGetFormattedCounterValue.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(Formatted)]
        self.dll.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        self.query = ctypes.c_void_p()
        if self.dll.PdhOpenQueryW(None, 0, ctypes.byref(self.query)):
            raise OSError("PDH query unavailable")
        self.counters = {}
        for name, path in self.PATHS.items():
            handle = ctypes.c_void_p()
            if self.dll.PdhAddEnglishCounterW(self.query, path, 0, ctypes.byref(handle)) == 0:
                self.counters[name] = handle
        self.dll.PdhCollectQueryData(self.query)
    def sample(self):
        if self.dll.PdhCollectQueryData(self.query):
            return {}
        out = {}
        for name, handle in self.counters.items():
            value = self.Formatted()
            if self.dll.PdhGetFormattedCounterValue(handle, 0x200, None, ctypes.byref(value)) == 0 and value.status in (0, 1):
                out[name] = round(value.value.doubleValue, 2)
        return out
    def close(self):
        self.dll.PdhCloseQuery(self.query)

class LinuxCounters:
    def __init__(self):
        self.last = None
    def sample(self):
        mem = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            mem[key] = int(rest.split()[0])
        v = dict(line.split() for line in Path("/proc/vmstat").read_text().splitlines())
        now = time.monotonic()
        result = {"available_ram_mib":round(mem["MemAvailable"]/1024,2),
                  "committed_bytes":mem["Committed_AS"]*1024,
                  "commit_limit_bytes":mem["CommitLimit"]*1024}
        if mem.get("SwapTotal"):
            result["pagefile_usage_pct"] = round(100*(mem["SwapTotal"]-mem["SwapFree"])/mem["SwapTotal"],2)
        if self.last:
            t, prior = self.last
            dt = max(now-t, .001)
            for key, field in [("pswpin","swap_pages_in_per_s"),("pswpout","swap_pages_out_per_s"),("pgmajfault","major_faults_per_s")]:
                result[field] = round(max(0,int(v[key])-int(prior[key]))/dt,2)
        self.last = now, v
        return result
    def close(self):
        pass

def public_summary_prefix(text):
    """Extract only the leading, explicitly public JSON summary; ignore other fields."""
    match = re.match(r'\s*(?:\x60\x60\x60(?:json)?\s*)?\{\s*"summary"\s*:\s*(")', text)
    if not match:
        return "", False
    value = text[match.start(1):]
    try:
        decoded, _ = json.JSONDecoder().raw_decode(value)
        return (decoded[:1200], True) if isinstance(decoded, str) else ("", False)
    except ValueError:
        # Decode only complete JSON escapes in the partial string; never show code or
        # arbitrary free-form output. The buffer is bounded independently of raw output.
        tail = value[1:]
        # Stop at a closing unescaped quotation mark (invalid JSON otherwise).
        partial = re.match(r'(?:[^"\\\x00-\x1f]|\\["\\/bfnrt]|\\u[0-9a-fA-F]{4})*', tail).group(0)
        try:
            return json.loads('"' + partial + '"')[:1200], False
        except (ValueError, UnicodeError):
            return "", False


class Telemetry:
    def __init__(self, clean_summary=None, trace_path=None):
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.request_start = None
        self.first_output = None
        self.request_count = 0
        self.inference_seconds = 0.0
        self.finished_at = None
        self.content_chars = self.reasoning_chars = 0
        self.summary_buffer = ""
        self.summary_complete = False
        self.clean_summary = clean_summary or (lambda value: value)
        self.trace = None
        self.trace_kind = None
        if trace_path is not None:
            try:
                self.trace = Path(trace_path).open("a", encoding="utf-8")
            except OSError:
                pass
        self.usage = {}
        self.mode = "idle"
        self.memory = {}
        self.stop = threading.Event()
        threading.Thread(target=self._sample, daemon=True).start()

    def _sample(self):
        sensor = None
        try:
            sensor = WindowsCounters() if os.name == "nt" else LinuxCounters()
            while not self.stop.is_set():
                try:
                    sample = sensor.sample()
                    with self.lock:
                        self.memory = sample
                except (OSError, ValueError, KeyError):
                    pass
                if self.stop.wait(2):
                    break
        except (OSError, AttributeError, ValueError):
            pass
        finally:
            if sensor:
                sensor.close()

    def _trace(self, kind, value):
        # Local-only provider output. It is not part of the remote status or transcript.
        if not self.trace or not value:
            return
        try:
            if kind != self.trace_kind:
                self.trace.write("\n\n--- " + kind + " ---\n")
                self.trace_kind = kind
            self.trace.write(value)
            self.trace.flush()
        except (OSError, UnicodeError):
            try:
                self.trace.close()
            except OSError:
                pass
            self.trace = None

    def begin(self, streaming):
        with self.lock:
            self.request_start = time.monotonic()
            self.first_output = None
            self.finished_at = None
            self.request_count += 1
            self.content_chars = self.reasoning_chars = 0
            self.summary_buffer = ""
            self.summary_complete = False
            self.usage = {}
            self.mode = "stream" if streaming else "non_stream"
            self._trace("REQUEST " + str(self.request_count), time.strftime("%Y-%m-%d %H:%M:%S"))

    def non_stream(self):
        with self.lock:
            self.mode = "non_stream"

    def delta(self, content="", reasoning=""):
        with self.lock:
            if content or reasoning:
                if self.first_output is None and self.mode == "stream":
                    self.first_output = time.monotonic()
                self.content_chars += len(content)
                self.reasoning_chars += len(reasoning)
                self._trace("MODEL REASONING", reasoning)
                self._trace("MODEL RESPONSE", content)
                if content and not self.summary_complete and len(self.summary_buffer) < 4096:
                    self.summary_buffer += content[:4096-len(self.summary_buffer)]
                    _, self.summary_complete = public_summary_prefix(self.summary_buffer)

    def set_usage(self, usage):
        if isinstance(usage, dict):
            with self.lock:
                self.usage = {k:usage[k] for k in ("prompt_tokens","completion_tokens","total_tokens") if type(usage.get(k)) is int and usage[k]>=0}
                detail=usage.get("completion_tokens_details")
                if isinstance(detail,dict) and type(detail.get("reasoning_tokens")) is int:
                    self.usage["reasoning_tokens"]=detail["reasoning_tokens"]

    def end(self):
        with self.lock:
            if self.request_start is not None and self.finished_at is None:
                self.finished_at = time.monotonic()
                self.inference_seconds += self.finished_at-self.request_start
                self._trace("REQUEST COMPLETE", time.strftime("%Y-%m-%d %H:%M:%S"))

    def close(self):
        self.end()
        self.stop.set()
        with self.lock:
            if self.trace:
                try:
                    self.trace.close()
                except OSError:
                    pass
                self.trace = None

    def snapshot(self):
        with self.lock:
            now=time.monotonic()
            end=self.finished_at or now
            elapsed=max(0,end-self.request_start) if self.request_start is not None else 0
            generation=max(0,end-self.first_output) if self.first_output is not None else None
            estimate=round((self.content_chars+self.reasoning_chars)/4)
            actual=self.usage.get("completion_tokens")
            count=actual if actual is not None else estimate
            rate=round(count/max(generation,.001),2) if generation is not None and generation>=.5 else None
            summary, _ = public_summary_prefix(self.summary_buffer)
            summary = self.clean_summary(summary)
            return {"mode":self.mode,"request_count":self.request_count,
                    "request_active":self.request_start is not None and self.finished_at is None,
                    "request_elapsed_s":round(elapsed,1),"job_elapsed_s":round(now-self.started,1),
                    "inference_elapsed_s":round(self.inference_seconds+(elapsed if self.finished_at is None else 0),1),
                    "ttft_s":round(self.first_output-self.request_start,2) if self.first_output is not None else None,
                    "generated_tokens":count,"token_count_source":"provider" if actual is not None else "estimated_chars_div_4",
                    "generation_tokens_per_s":rate,
                    "content_chars":self.content_chars,"reasoning_chars":self.reasoning_chars,
                    "public_summary":summary,"usage":dict(self.usage),
                    "host_memory":dict(self.memory)}

def read_sse(response, telemetry):
    """Reassemble OpenAI-compatible delta content; trace provider text locally only."""
    output, size, finish, done, usage = [], 0, None, False, {}
    for raw in response:
        if len(raw)>MAX_OUTPUT:
            raise ValueError("oversized streaming event")
        if not raw.startswith(b"data:"):
            continue
        data=raw[5:].strip()
        if data==b"[DONE]":
            done=True
            break
        msg=json.loads(data)
        if msg.get("error"):
            raise ValueError("provider reported streaming error")
        if isinstance(msg.get("usage"),dict):
            usage=msg["usage"]
            telemetry.set_usage(usage)
        for choice in msg.get("choices",[]):
            if choice.get("index",0)!=0:
                continue
            delta=choice.get("delta") or {}
            content=delta.get("content") or ""
            reasoning=delta.get("reasoning_content") or delta.get("reasoning") or ""
            content=content if isinstance(content,str) else ""
            reasoning=reasoning if isinstance(reasoning,str) else ""
            size+=len(content)+len(reasoning)
            if size>MAX_OUTPUT:
                raise ValueError("oversized streaming completion")
            telemetry.delta(content,reasoning)
            if content:
                output.append(content)
            if choice.get("finish_reason") is not None:
                finish=choice["finish_reason"]
    if not done and finish is None:
        raise ValueError("incomplete streaming response")
    return {"choices":[{"message":{"content":"".join(output)},"finish_reason":finish}],"usage":usage}
