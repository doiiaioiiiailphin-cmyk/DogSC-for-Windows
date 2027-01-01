"""Source-time thumbnail requests for DogSC's filmstrip and overlay lanes."""
from __future__ import annotations

from functools import lru_cache
import av
import numpy as np
from PySide6.QtGui import QColorSpace, QImage
from av.video.reformatter import Interpolation

from .jobs import Job, image_bgr, thumb_pool
from .media import kind
from .timeline_metrics import nearest


def _video_sdr(codec=None, color_trc=None, color_primaries=None):
    transfer=color_trc if color_trc is not None else getattr(codec,"color_trc",None)
    primaries=color_primaries if color_primaries is not None else getattr(codec,"color_primaries",None)
    return transfer in (1,2,6) and primaries in (1,2,5,6)


def display_sdr(image,codec=None,*,color_trc=None,color_primaries=None):
    """Convert an untagged QImage from SDR video. Never retag a shared buffer."""
    # Core Media's SDR display transfer (Rec.709-A), followed by the sRGB
    # target of the Windows editor. Keep tagged sRGB/HDR and stills intact.
    if image.isNull() or image.colorSpace().isValid() or not _video_sdr(codec,color_trc,color_primaries):
        return image
    # bits() below needs a detached buffer on both preview decode threads.
    # Avoid concurrent PySide overload resolution for the copy constructor.
    image=image.copy()
    if image.format() in (QImage.Format.Format_BGR888,QImage.Format.Format_RGB888):
        data=np.ndarray((image.height(),image.width(),3),dtype=np.uint8,buffer=image.bits(),
                        strides=(image.bytesPerLine(),3,1))
        data[:]=_sdr_table()[data]
        image.setColorSpace(QColorSpace(QColorSpace.NamedColorSpace.SRgb))
        return image
    return _convert(image)


def _convert(image):
    image.setColorSpace(QColorSpace(QColorSpace.Primaries.SRgb,QColorSpace.TransferFunction.Gamma,1.96))
    return image.convertedToColorSpace(QColorSpace(QColorSpace.NamedColorSpace.SRgb))


@lru_cache(maxsize=1)
def _sdr_table():
    # Generate the byte table from Qt itself to keep monitor and filmstrip
    # on one transfer curve, including quantization at low code values.
    ramp=np.repeat(np.arange(256,dtype=np.uint8)[None,:,None],3,axis=2)
    converted=_convert(image_bgr(ramp))
    table=np.array([converted.pixelColor(i,0).red() for i in range(256)],dtype=np.uint8)
    table.flags.writeable=False
    return table


def display_rgb_array(array,color_trc,color_primaries):
    """Apply the identical display transfer to an RGB/BGR uint8 movie frame."""
    if (array.dtype!=np.uint8 or array.ndim!=3 or array.shape[2]!=3 or not array.size
            or not _video_sdr(None,color_trc,color_primaries)):
        return array
    import cv2
    return cv2.LUT(array,_sdr_table())


def decode_frame(path,time,overlay=False,cancel=lambda:False):
    """Use the frame covering time, never a frame across the next cut."""
    # EditorMediaSession.filmstripThumbnail and EditorTimelineSubcomponents.frame.
    bound_w,bound_h=(240,240) if overlay else (220,140)
    still=kind(path)=="image"
    with av.open(str(path),options={"protocol_whitelist":"file,crypto,data"}) as media:
        if not media.streams.video or cancel():
            return None
        stream=media.streams.video[0]
        codec=stream.codec_context
        stream.thread_type="SLICE"
        codec.thread_count=2
        offset=stream.start_time or 0
        if time>0 and not still:
            try:
                media.seek(offset+int(time/stream.time_base),stream=stream,backward=True)
            except av.error.FFmpegError:
                pass
        chosen=None
        for frame in media.decode(stream):
            if cancel():
                return None
            if still or frame.pts is None:
                chosen=frame
                break
            t=float((frame.pts-offset)*stream.time_base)
            if t>time+1e-7:
                if chosen is None:
                    chosen=frame
                break
            chosen=frame
            if t>=time-1e-7 or (frame.duration and t+float(frame.duration*stream.time_base)>time+1e-7):
                break
        if chosen is None or cancel():
            return None
        turn=(int(getattr(chosen,"rotation",0))//90)%4
        if turn%2:
            bound_w,bound_h=bound_h,bound_w
        ratio=min(bound_w/chosen.width,bound_h/chosen.height,1.)
        rgb=chosen.reformat(width=max(1,nearest(chosen.width*ratio)),height=max(1,nearest(chosen.height*ratio)),
                            format="bgr24",interpolation=(Interpolation.AREA|Interpolation.FULL_CHR_H_INT|
                                                          Interpolation.ACCURATE_RND)).to_ndarray()
        image=image_bgr(np.ascontiguousarray(np.rot90(rgb,k=turn) if turn else rgb))
        if still or chosen.format.is_rgb:
            return image
        return display_sdr(image,codec)


def filmstrip_neighbors(owner,path,start,duration,overlay):
    """TimelineScalePictures.nearest, restricted to this segment's clock.

    While reflow changes the tile grid, keep showing decoded samples while
    the exact requests are pending. Never borrow a frame across an edit.
    """
    from bisect import bisect_left
    ticks=10 if overlay else 600
    lo,hi=start*ticks,(start+duration)*ticks
    frames={key[2]:frame for key,frame in getattr(owner,"cache",{}).items()
            if isinstance(key,tuple) and len(key)==4 and key[:2]==("timeline.image",path)
            and key[3]==overlay and frame is not None and not frame.isNull()
            and (lo<=key[2]<hi or duration==0 and key[2]==nearest(lo))}
    clock=sorted(frames)
    def lookup(time):
        if not clock:
            return None
        at=time*ticks
        i=bisect_left(clock,at)
        if i==len(clock) or (i and at-clock[i-1]<=clock[i]-at):
            i-=1
        return frames[clock[i]]
    return lookup


def cached_frame(owner,path,time,overlay=False):
    if not path or getattr(owner,"closed",False):
        return None
    if not hasattr(owner,"waiting"):
        return owner.get(path,time,240 if overlay else 220,240 if overlay else 140)
    # Same grid as the original shared actor. Never quantize a request to
    # two decimal places: a long zoom can place separate cuts within 10 ms.
    tick=0 if kind(path)=="image" else int(time*10) if overlay else nearest(time*600)
    key=("timeline.image",path,tick,overlay)
    if key in owner.cache:
        owner.cache.move_to_end(key)
        return owner.cache[key]
    if key in owner.waiting or len(owner.waiting)>=28:
        return None
    def read(progress,cancel):
        return decode_frame(path,time,overlay,cancel)
    def complete(frame):
        owner.waiting.pop(key,None)
        if owner.closed:
            return
        owner.cache[key]=frame
        if len(owner.cache)>420:
            owner.cache.popitem(last=False)
        owner.ready.emit()
    owner.waiting[key]=Job(read,complete,lambda exc:complete(None),executor=thumb_pool)
    return None

