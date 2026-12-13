"""Short table sounds. Only the audio worker touches files or the Windows output device."""
from __future__ import annotations

import ctypes
import math
import struct
import threading
import time
import wave
from array import array
from collections import deque
from pathlib import Path

import win32event

from . import diag

RATE = 44100
SOUNDS = Path(__file__).resolve().parent.parent / 'assets' / 'sounds'
# WinMM can take 30–40 ms to return the first completed buffers. Keep ~50 ms
# ready during a burst while mixing contacts at precise offsets within each block.
BLOCK = RATE // 120
BUFFER_COUNT = 6
MAX_VOICES = 16
# Apply the contact cooldown per pair, never to the entire rack.
GAPS = {'cue': .04, 'ball': .016, 'rail': .025, 'pocket': .015}
CLUSTER = {'cue': .005, 'ball': .0035, 'rail': .006, 'pocket': .006}
# Keep the attack, then ease into a lower room tone with a raised cosine.
# The slope is zero at both ends. Pocket samples use their full decay.
RELEASE = tuple(.65 + .35 * math.cos(math.pi * max(0., i / RATE - .012) / .036)
                for i in range(round(.048 * RATE)))


def _samples():
    """Read the numbered takes in order of impact strength."""
    sounds = {}
    for kind in GAPS:
        takes = sounds[kind] = []
        paths = [p for p in SOUNDS.glob(f'{kind}-*.wav') if p.stem.split('-')[-1].isdigit()]
        for path in sorted(paths, key=lambda p: int(p.stem.split('-')[-1])):
            try:
                with wave.open(str(path), 'rb') as source:
                    if source.getparams()[:3] != (1, 2, RATE) or not 0 < source.getnframes() <= RATE * 3:
                        raise ValueError('expected short mono PCM16 at 44100 Hz')
                    data = source.readframes(source.getnframes())
                    if len(data) != source.getnframes() * 2:
                        raise ValueError('incomplete PCM')
                    takes.append(array('h', data))
            except (OSError, EOFError, ValueError, wave.Error) as error:
                diag.log(f'audio: skipping {path.name}: {error}')
        if not takes:
            diag.log(f'audio: no samples for {kind}')
    return sounds


def _limit(value):
    """Leave quiet hits alone and bend loud overlapping peaks towards full scale."""
    excess = abs(value) - 24000
    if excess <= 0:
        return int(value)
    return int(math.copysign(24000 + 8500 * excess / (8500 + excess), value))


class Mixer:
    """Single-owner mix of real impacts. The sample clock also supports offline previews."""

    def __init__(self):
        self.samples = _samples()
        self.clear()

    def clear(self):
        self.voices = []
        self.pending = []
        self.last = {}
        self.recent = {}
        self.origin = None
        self.frames = 0

    def play(self, kind, strength, when=None, source=None):
        if not self.samples.get(kind) or not math.isfinite(strength) or strength < 0:
            return
        if kind in ('ball', 'rail') and strength < .014:
            return
        if when is None:
            when = (self.origin or 0.) + self.frames / RATE
        self.pending.append((when, kind, min(1., strength), source))

    def _schedule(self, frame_count):
        """Group only unresolved transients, preserving the spacing of the rest of the frame."""
        self.pending.sort(key=lambda hit: hit[0])
        first = self.pending[0][0]
        # The device doesn't render silence between shots. Once active, anchor late
        # batches together rather than clamping every late onset to sample zero.
        if self.origin is None or not self.voices or (first - self.origin) * RATE < self.frames:
            self.origin = first - self.frames / RATE
        timeline = []
        future = []
        latest = {}
        for hit in self.pending:
            when, kind, _, source = hit
            if when - self.last.get((kind, source), -1.) < GAPS[kind]:
                continue
            offset = round((when - self.origin) * RATE) - self.frames
            start, group = latest.get(kind, (-1., None))
            if group is None or when - start >= CLUSTER[kind]:
                if offset >= frame_count:
                    future.append(hit)
                    continue
                group = []
                latest[kind] = (when, group)
            group.append(hit)
            timeline.append((hit, group, offset))
        self.pending = future

        # Reserve slots in timestamp order across all sound types. Only commit
        # cooldowns and sample choices for hits that survive until rendering.
        slots = []
        for voice in self.voices:
            (protected, level, _), _, pos, _ = voice
            remaining = level / (1 + (pos / (RATE * .015)) ** 2)
            slots.append(((protected, remaining), voice, None))
        selected = {}
        for hit, group, offset in timeline:
            when, kind, strength, source = hit
            if hit is group[0]:
                # A repeated pair must not displace an independent contact.
                chosen = selected[kind] = {}
                for candidate in sorted(group, key=lambda item: -item[2]):
                    stamp, _, _, pair = candidate
                    if any(other and other[1] == kind and other[3] == pair and stamp - other[0] < GAPS[kind]
                           for _, _, other in slots):
                        continue
                    chosen.setdefault(pair, candidate)
                    if len(chosen) == 2:
                        break
            if selected[kind].get(source) is not hit:
                continue
            if offset >= frame_count:
                self.pending.append(hit)
                continue
            priority = (kind in ('cue', 'pocket'), strength)
            if len(slots) >= MAX_VOICES:
                weakest = min(range(len(slots)), key=lambda i: slots[i][0])
                if priority < slots[weakest][0]:
                    continue
                slots.pop(weakest)
            slots.append((priority, None, hit))

        self.voices = [voice for _, voice, _ in slots if voice is not None]
        for _, _, hit in slots:
            if hit is not None:
                when, kind, strength, source = hit
                self._start(kind, strength, when, source, round((when - self.origin) * RATE) - self.frames)

    def _start(self, kind, strength, when, source, offset):
        takes = self.samples[kind]
        priority = (kind in ('cue', 'pocket'), strength, kind)
        self.last[kind, source] = when
        # A pocket drop still has an audible thud even if the ball barely rolls in.
        if kind == 'pocket':
            take = min(1., strength * 3)
            gain = .58 + .42 * strength ** .5
        else:
            take = strength
            gain = strength ** .48
        target = round(take * (len(takes) - 1))
        if kind in ('ball', 'cue') and len(takes) > 1:
            recent = self.recent.setdefault(kind, deque(maxlen=2 if len(takes) >= 5 else 1))
            target = min((i for i in range(len(takes)) if i not in recent), key=lambda i: abs(i - target))
            recent.append(target)
        self.voices.append((priority, takes[target], -offset, gain))

    def render(self, frame_count, volume=100):
        """Return mono signed PCM16 bytes. Gain only affects this application's stream."""
        if self.pending:
            self._schedule(frame_count)
        self.frames += frame_count
        if not self.voices:
            return bytes(2 * frame_count)
        mix = [0.] * frame_count
        remaining = []
        for priority, sample, start, gain in self.voices:
            scale = gain * volume / 100
            stop = min(len(sample), start + frame_count)
            if priority[2] == 'pocket':
                for pos in range(max(0, start), stop):
                    mix[pos - start] += sample[pos] * scale
            else:
                for pos in range(max(0, start), stop):
                    decay = RELEASE[pos] if pos < len(RELEASE) else .3
                    mix[pos - start] += sample[pos] * scale * decay
            if start + frame_count < len(sample):
                remaining.append((priority, sample, start + frame_count, gain))
        self.voices = remaining
        return array('h', map(_limit, mix)).tobytes()


class _Header(ctypes.Structure):
    """WAVEHDR, with pointer-sized user and driver fields even on x64."""
    _fields_ = [('data', ctypes.c_void_p), ('length', ctypes.c_uint), ('recorded', ctypes.c_uint),
                ('user', ctypes.c_size_t), ('flags', ctypes.c_uint), ('loops', ctypes.c_uint),
                ('next', ctypes.c_void_p), ('reserved', ctypes.c_size_t)]


def _check(result, operation):
    if result:
        raise OSError(f'{operation} returned MMRESULT {result}')


class _WaveOut:
    """WinMM signals the same event as incoming hits. Never call Python from a driver callback."""

    # A failed close leaves the driver holding pointers to our audio and event handle.
    # Keep both alive even after player shutdown and retire the old device before reopening.
    _closing = set()
    _close_lock = threading.Lock()

    def __init__(self, wake):
        self.wake = wake
        api = self.api = ctypes.WinDLL('winmm', winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        handle = ctypes.c_void_p
        api.waveOutOpen.argtypes = [ctypes.POINTER(handle), ctypes.c_uint, ctypes.c_char_p,
                                    ctypes.c_size_t, ctypes.c_size_t, ctypes.c_uint]
        for call in (api.waveOutPrepareHeader, api.waveOutWrite, api.waveOutUnprepareHeader):
            call.argtypes = [handle, ctypes.POINTER(_Header), ctypes.c_uint]
        api.waveOutReset.argtypes = api.waveOutClose.argtypes = [handle]
        self.handle = handle()
        self.headers = []
        fmt = struct.pack('<HHIIHHH', 1, 1, RATE, RATE * 2, 2, 16, 0)  # WAVEFORMATEX, PCM
        # WAVE_MAPPER selects the default device. CALLBACK_EVENT wakes the worker on completion.
        _check(api.waveOutOpen(ctypes.byref(self.handle), 0xffffffff, fmt, int(wake), 0, 0x50000),
               'waveOutOpen')
        try:
            for _ in range(BUFFER_COUNT):
                header = _Header()
                header.buffer = ctypes.create_string_buffer(2 * BLOCK)
                header.data = ctypes.addressof(header.buffer)
                header.length = len(header.buffer)
                header.sent = None
                _check(api.waveOutPrepareHeader(self.handle, ctypes.byref(header), ctypes.sizeof(header)),
                       'waveOutPrepareHeader')
                header.prepared = True
                self.headers.append(header)
        except Exception:
            self.close()
            raise

    def fill(self, mixer, volume):
        now = time.monotonic()
        for header in self.headers:
            if header.sent is not None and not header.flags & 1:  # WHDR_DONE
                if now - header.sent > .5:
                    raise OSError('waveOut playback stalled')
                continue
            header.sent = None
            if mixer.pending or mixer.voices:
                data = mixer.render(BLOCK, volume)
                ctypes.memmove(header.data, data, len(data))
                _check(self.api.waveOutWrite(self.handle, ctypes.byref(header), ctypes.sizeof(header)),
                       'waveOutWrite')
                header.sent = now
        return any(header.sent is not None for header in self.headers)

    def reset(self):
        _check(self.api.waveOutReset(self.handle), 'waveOutReset')
        for header in self.headers:
            header.sent = None

    @classmethod
    def retry_close(cls):
        with cls._close_lock:
            for output in tuple(cls._closing):
                output._release(0.)
            if cls._closing:
                raise OSError('audio driver still owns a previous output')

    def close(self):
        with self._close_lock:
            self._closing.add(self)
            self._release(.08)

    def _release(self, timeout):
        deadline = time.monotonic() + timeout  # One budget for all buffers.
        reset = self.api.waveOutReset(self.handle)
        while True:
            errors = []
            for header in self.headers:
                if header.prepared:
                    result = self.api.waveOutUnprepareHeader(self.handle, ctypes.byref(header), ctypes.sizeof(header))
                    header.prepared = bool(result)
                    errors.append(result)
            remaining = deadline - time.monotonic()
            if 33 not in errors or remaining <= 0:  # WAVERR_STILLPLAYING
                break
            time.sleep(min(.01, remaining))
        result = self.api.waveOutClose(self.handle)
        if not result:
            self._closing.discard(self)
        if timeout and (reset or any(errors) or result):
            diag.log(f'audio: waveOut shutdown results {[reset, *errors, result]}')


class SoundPlayer:
    """Transfer timestamped impacts to the audio thread without delaying physics."""

    def __init__(self):
        self._lock = threading.Lock()
        self._wake = win32event.CreateEvent(None, False, False, None)
        self._thread = None
        self._volume = 0
        self._pending = deque(maxlen=256)
        self._reset = False
        self._closed = False
        self._unavailable = False
        self._restart_at = None

    @property
    def unavailable(self):
        return self._unavailable

    def retry_if_stopped(self, percent):
        """The UI can retry a failed worker once. Live devices handle their own retries."""
        deadline = self._restart_at
        if deadline is not None and time.monotonic() >= deadline:
            self.set_volume(percent)

    def _worker_failed(self):
        # Called under the lock. Don't replay contacts queued for the old device.
        self._thread = None
        self._pending.clear()
        self._volume = 0
        if not self._unavailable:
            self._restart_at = time.monotonic() + 2.
        self._unavailable = True

    def set_volume(self, percent):
        percent = max(0, min(100, int(percent)))
        with self._lock:
            if self._closed:
                return False
            self._restart_at = None
            if self._volume == percent and not (percent and self._unavailable):
                return True
            if percent and self._thread is None:
                try:
                    worker = threading.Thread(target=self._run, name='Billiards-audio', daemon=True)
                    worker.start()
                except (RuntimeError, OSError) as error:
                    self._worker_failed()
                    diag.log(f'audio: could not start playback thread: {error}')
                    return False
                self._thread = worker
            self._volume = percent
            if not percent or self._unavailable:
                self._pending.clear()
                self._reset = True
        win32event.SetEvent(self._wake)
        return True

    def play(self, kind, strength):
        self.play_batch([(kind, strength, time.perf_counter(), None)])

    def play_batch(self, contacts):
        """Publish a complete simulation frame before waking the mixer."""
        with self._lock:
            if not self._volume or self._closed:
                return
            notify = not self._pending
            self._pending.extend(contacts)
        if notify:
            win32event.SetEvent(self._wake)

    def clear(self):
        with self._lock:
            self._pending.clear()
            self._reset = True
        win32event.SetEvent(self._wake)

    def close(self):
        with self._lock:
            self._closed = True
            self._pending.clear()
        win32event.SetEvent(self._wake)
        if self._thread is not None:
            self._thread.join(.2)  # A faulty audio driver must not hold up desktop recovery.

    def _run(self):
        output = None
        retry_at = 0.
        try:
            mixer = Mixer()
            while True:
                with self._lock:
                    if self._closed:
                        return
                    volume = self._volume
                    reset, self._reset = self._reset, False
                    hits = list(self._pending)
                    self._pending.clear()
                if reset:
                    mixer.clear()
                    retry_at = 0.
                busy = False
                try:
                    if reset and output is not None:
                        if volume:
                            output.reset()
                        else:
                            output.close()
                            output = None
                    if output is None and time.monotonic() >= retry_at:
                        _WaveOut.retry_close()
                        if volume:
                            output = _WaveOut(self._wake)
                        retry_at = 0.
                        self._unavailable = False
                    if output is not None:
                        now = time.perf_counter()
                        for kind, strength, when, source in hits:
                            if now - when < .15:
                                mixer.play(kind, strength, when, source)
                        if not self._reset and not self._closed:
                            busy = output.fill(mixer, volume)
                except OSError as error:
                    first_error = not self._unavailable
                    self._unavailable = True
                    if output is not None:
                        output.close()
                        output = None
                    mixer.clear()
                    if first_error:
                        diag.log(f'audio: {error}; retrying in the background')
                    retry_at = time.monotonic() + 2.
                wait = 500 if busy else win32event.INFINITE
                if retry_at:
                    wait = max(1, math.ceil((retry_at - time.monotonic()) * 1000))
                win32event.WaitForSingleObject(self._wake, wait)
        except Exception as error:
            diag.log(f'audio disabled: {error!r}')
        finally:
            try:
                if output is not None:
                    output.close()
            finally:
                with self._lock:
                    if not self._closed:
                        self._worker_failed()
