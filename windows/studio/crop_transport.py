"""NativeMonitorProgressNSView and the paused frame policy for crop edits."""
from __future__ import annotations

from contextlib import closing

from engine.media import VideoReader

from .document import clamp
from .jobs import Job
from .timeline_frames import display_sdr


def scrub_time(position, start, duration):
    """EditorPlaybackSurface.swift:560–562 keeps the last pixel on this cut."""
    return start+clamp(position,0.,max(0.,duration-min(1/600.,duration/2)))


def timestamp(seconds):
    """EditorView+ToolbarAndStage.swift:707–710 uses total minutes."""
    cs=int(max(0.,seconds)*100)
    return f"{cs//6000:02}:{cs//100%60:02}.{cs%100:02}"


def read_frame(path, when):
    # Use the same on-or-before PTS rule and SDR transfer as the programme.
    # Seeking a thumbnail at or *after* a cut can show the next segment.
    with closing(VideoReader(path)) as reader:
        reader.display_transfer=display_sdr
        return reader.at(when)


class CropTransport:
    """Decode at most one frame at a time and retain just the newest request."""
    def __init__(self, monitor):
        self.monitor=monitor
        self.active=None
        self.pending=None
        self.generation=0

    def cancel(self):
        self.generation+=1
        self.pending=None
        if self.active:
            self.active.cancel()

    def decode(self,clip,entering=False):
        m=self.monitor
        self.generation+=1
        now=m.doc.position
        local=scrub_time(now-clip["start"],0.,clip["duration"])
        stamp=clip["in"]+local*clip["speed"]
        self.pending=(self.generation,clip["id"],clip["path"],stamp,entering,now,
                      m.doc.revision,tuple(m.doc.selection),m.epoch)
        if self.active is None:
            self._start()

    def _start(self):
        token,ident,path,stamp,entering,now,revision,selection,epoch=self.pending
        self.pending=None

        def read(progress,cancel):
            if not cancel():
                return read_frame(path,stamp)

        def ready(image=None,error=None):
            self.active=None
            m=self.monitor
            if m.closed:
                return
            if self.pending is not None:
                self._start()
            if (revision!=m.doc.revision or m.playing or m.epoch!=epoch
                    or entering and tuple(m.doc.selection)!=selection):
                return
            # Show a completed, slightly late frame only within this same
            # crop gesture. Entry, cancellation and release still seek exactly.
            live=(m.scrubbing and not entering and m.cropping==ident and error is None)
            if not live and (token!=self.generation or now!=m.doc.position):
                return
            current=m.doc.lookup(ident)
            if not current or m.doc.locked(current):
                return
            if error is not None:
                m.error.emit(str(error))
            elif image is not None and entering and m.canvas.crop is None:
                m.enter_crop(current,image)
            elif image is not None and m.canvas.crop is not None and m.cropping==ident:
                m.canvas.crop_source=image
                m.canvas.update()

        self.active=Job(read,ready,lambda exc:ready(error=exc))

