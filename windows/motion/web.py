"""Dedicated off-screen Qt WebEngine process. Nothing here runs in the editor."""
from __future__ import annotations

from fractions import Fraction
import json
import math
from pathlib import Path
from secrets import randbits
import sys
import threading

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QObject, QRect, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
from PySide6.QtWebEngineCore import (
    QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings,
    QWebEngineUrlRequestInfo, QWebEngineUrlRequestInterceptor, QWebEngineUrlRequestJob,
    QWebEngineUrlScheme, QWebEngineUrlSchemeHandler,
)
from PySide6.QtWebEngineWidgets import QWebEngineView

from .runtime import CONTROLLED, CSP
from .elements import MEASURE

SCHEME = b"dogsc-motion"
URL = QUrl("dogsc-motion:/frame.html")


class Requests(QWebEngineUrlRequestInterceptor):
    """Allow one memory-backed document, inline images and fonts, nothing else."""
    def interceptRequest(self, info):
        kind = QWebEngineUrlRequestInfo.ResourceType
        url, resource = info.requestUrl(), info.resourceType()
        document = resource == kind.ResourceTypeMainFrame and url == URL
        data = url.scheme() == "data" and resource in (kind.ResourceTypeImage, kind.ResourceTypeFontResource)
        if not (document or data):
            info.block(True)


class Source(QWebEngineUrlSchemeHandler):
    def __init__(self, profile, html):
        super().__init__(profile)
        self.content = html.encode("utf-8")
        self.sent = False

    def requestStarted(self, job):
        if job.requestUrl() != URL or self.sent or job.requestMethod() != b"GET":
            job.fail(QWebEngineUrlRequestJob.Error.RequestDenied)
            return
        self.sent = True
        data = QBuffer(job)
        data.setData(self.content)
        data.open(QIODevice.OpenModeFlag.ReadOnly)
        job.setAdditionalResponseHeaders({
            QByteArray(b"Content-Security-Policy"): QByteArray(CSP.encode("ascii")),
            QByteArray(b"X-DNS-Prefetch-Control"): QByteArray(b"off"),
        })
        job.reply(b"text/html", data)


class Page(QWebEnginePage):
    def __init__(self, profile, view):
        super().__init__(profile, view)
        self.initial = True
        self.setBackgroundColor(QColor(0, 0, 0, 0))
        self.setAudioMuted(True)
        self.permissionRequested.connect(lambda permission: permission.deny())
        self.fileSystemAccessRequested.connect(lambda request: request.reject())
        self.fullScreenRequested.connect(lambda request: request.reject())
        js = QWebEngineScript()
        js.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        js.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        js.setRunsOnSubFrames(True)
        js.setSourceCode(CONTROLLED)
        self.scripts().insert(js)
        options = self.settings()
        options.setUnknownUrlSchemePolicy(QWebEngineSettings.UnknownUrlSchemePolicy.DisallowUnknownUrlSchemes)
        for key in (
            "JavascriptCanOpenWindows", "JavascriptCanAccessClipboard", "JavascriptCanPaste",
            "LocalStorageEnabled", "LocalContentCanAccessRemoteUrls", "LocalContentCanAccessFileUrls",
            "HyperlinkAuditingEnabled", "ErrorPageEnabled", "PluginsEnabled", "PdfViewerEnabled",
            "FullScreenSupportEnabled", "ScreenCaptureEnabled", "WebGLEnabled", "Accelerated2dCanvasEnabled",
            "AutoLoadIconsForPage", "TouchIconsEnabled", "FocusOnNavigationEnabled", "ShowScrollBars",
            "AllowRunningInsecureContent", "AllowGeolocationOnInsecureOrigins", "AllowWindowActivationFromJavaScript",
            "DnsPrefetchEnabled", "NavigateOnDropEnabled", "ForceDarkMode",
        ):
            options.setAttribute(getattr(QWebEngineSettings.WebAttribute, key), False)
        options.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, True)

    def acceptNavigationRequest(self, url, navigation_type, main_frame):
        if self.initial and main_frame and url == URL:
            self.initial = False
            return True
        return False

    def createWindow(self, window_type):
        return None

    def chooseFiles(self, mode, old_files, accepted_types):
        return []

    def javaScriptAlert(self, origin, message):
        pass

    def javaScriptConfirm(self, origin, message):
        return False

    def javaScriptPrompt(self, origin, message, default):
        return False, ""

    def javaScriptConsoleMessage(self, level, message, line, source):
        # Author-generated logs never share the worker's control pipe.
        pass


class Renderer(QObject):
    pose = Signal(object)

    def __init__(self, app, payload, send):
        super().__init__(app)
        self.app = app
        self.send = send
        self.width, self.height = int(payload["width"]), int(payload["height"])
        self.rate = Fraction(str(payload["fps"])).limit_denominator(100000)
        self.times = payload.get("sample_times")
        self.frames = len(self.times) if self.times else math.ceil(float(payload["duration"]) * self.rate - 1e-7)
        self.path = Path(payload["output"])
        if not (2 <= self.width <= 16384 and 2 <= self.height <= 16384
                and 0 < self.rate <= 240 and self.frames > 0):
            raise ValueError("无效的画布、帧率或动效时长")
        self.index = 0
        self.inspect_only = bool(payload.get("inspect_only"))
        self.title_canvas = bool(payload.get("title_canvas"))
        self.designer = bool(self.title_canvas and self.times and payload.get("designer"))
        self.interactive = self.designer or bool(self.times and payload.get("interactive"))
        self.live_pixels = False
        self.span = float(payload.get("duration", 0.))
        self.inspect_frame = int(payload.get("inspect_frame", -1))
        self.closed = False
        self.stamp = QColor()
        self.check_color = QColor()
        self.profile = QWebEngineProfile(self)
        self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.NoCache)
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
        self.profile.downloadRequested.connect(lambda download: download.cancel())
        self.requests = Requests(self.profile)
        self.source = Source(self.profile, payload["html"])
        self.profile.setUrlRequestInterceptor(self.requests)
        self.profile.installUrlSchemeHandler(SCHEME, self.source)
        self.view = QWebEngineView()
        self.view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.page = Page(self.profile, self.view)
        self.accelerated = self.designer and bool(payload.get("live_preview"))
        if self.accelerated:
            self.page.settings().setAttribute(QWebEngineSettings.WebAttribute.Accelerated2dCanvasEnabled, True)
        self.view.setPage(self.page)
        # 1080 CSS px on the shorter side, including portrait and 4K projects.
        # Chromium's permitted zoom range is 0.25..5; very small previews are
        # rendered at that minimum then downsampled from premultiplied pixels.
        scale = min(self.width, self.height) / 1080
        zoom = min(5., max(.25, scale))
        self.check_x = round(18 * zoom)
        self.view.resize(round(self.width * zoom / scale), round(self.height * zoom / scale))
        self.view.setZoomFactor(zoom)
        self.view.show()
        self.page.loadFinished.connect(self.loaded)
        self.page.renderProcessTerminated.connect(self.terminated)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(lambda: self.fail("HTML 动效渲染超时"))
        if not self.times:
            # Interactive canvas workers never encode movies. Avoid loading
            # the video and array runtimes on their first editable frame.
            import av
            self.output = av.open(str(self.path), "w", format="mov")
            self.stream = self.output.add_stream("qtrle", rate=self.rate)
            self.stream.width, self.stream.height = self.width, self.height
            self.stream.pix_fmt = "argb"

    def start(self):
        self.timer.start(20000)
        self.page.load(URL)

    def loaded(self, ok):
        if self.closed:
            return
        if not ok:
            self.fail("无法加载 HTML 动效")
            return
        self.send(progress=0.)
        if self.interactive:
            self.timer.stop()
            self.pose.connect(self.draw_pose,Qt.ConnectionType.QueuedConnection)
            threading.Thread(target=self.receive,daemon=True).start()
        else:
            self.draw()

    def receive(self):
        try:
            for line in sys.stdin.buffer:
                self.pose.emit(json.loads(line))
        finally:
            self.pose.emit(None)

    def draw_pose(self, pose):
        if self.closed:
            return
        if pose is None:
            self.shutdown(0)
            return
        if not self.designer:
            self.times[0] = float(pose["time"])
            self.draw()
            return
        self.timer.start(15000)
        self.live_pixels = bool(pose.pop("rgba", False))
        if self.live_pixels:
            self.width, self.height = int(pose["size"]["width"]), int(pose["size"]["height"])
        state=json.dumps(pose,allow_nan=False,separators=(",",":"))
        setup=f"""const state = {state};
            dogsc.design(state.design,state.seconds,state.size,state.selected);
            dogsc.params(state.params);"""
        self.draw_title(float(pose["time"]),setup)

    def terminated(self, status, code):
        if not self.closed:
            self.fail(f"HTML 动效渲染进程已退出 ({code})")

    def draw(self):
        if self.closed:
            return
        self.timer.start(15000)
        time = float(self.times[self.index]) if self.times else float(self.index / self.rate)
        if self.title_canvas:
            self.draw_title(time)
            return
        js = ("(()=>{if(typeof window.__dogscDraw !== 'function')return 'missing';"
              f"window.__dogscDraw({time});return 'pending';}})()")
        self.page.runJavaScript(js, self.poll)

    def poll(self, status):
        if self.closed:
            return
        if status == "ready" and (self.inspect_only or self.index == self.inspect_frame):
            # Geometry comes from the same paused document as the encoded
            # frame. The application world has no author-defined JS objects.
            self.inspect_frame = -1
            self.page.runJavaScript(MEASURE, QWebEngineScript.ScriptWorldId.ApplicationWorld, self.measured)
        elif status == "ready":
            # RAF completes in Chromium's renderer, before its raster travels
            # to Qt. A marker in the compositor's top layer gives us a visual
            # fence independent of DPI, device speed and repeated static poses.
            # Wait for both the stamped and clean frame before reading pixels.
            self.stamp = QColor.fromRgb(randbits(24))
            self.check_color = QColor.fromRgb(randbits(24))
            js = """(() => {
              const el = document.createElement('dogsc-paint-fence');
              el.setAttribute('popover','manual');
              el.style.cssText = 'all:initial!important;display:block!important;position:fixed!important;'+
                'inset:0 auto auto 0!important;width:24px!important;height:24px!important;'+
                'pointer-events:none!important;z-index:2147483647!important;'+
                'background:linear-gradient(to right,%s 12px,%s 12px)!important';
              document.documentElement.appendChild(el);
              el.showPopover();
              window.__dogscPaintFence = el;
              return true;
            })()""" % (self.stamp.name(), self.check_color.name())
            self.page.runJavaScript(js, QWebEngineScript.ScriptWorldId.ApplicationWorld,
                                    lambda ok: self.wait_stamp(True))
        elif status == "pending":
            QTimer.singleShot(8, self.check)
        else:
            self.fail("HTML 动效脚本执行失败")

    def measured(self, value):
        if self.closed:
            return
        try:
            rows = json.loads(value)
            if not isinstance(rows, list) or not rows:
                raise ValueError()
            self.send(elements=rows)
        except (ValueError, TypeError, UnicodeError):
            if self.inspect_only:
                self.fail("读取动效元素失败")
                return
        if self.inspect_only:
            self.send(done=True)
            self.shutdown(0)
        else:
            self.poll("ready")

    def check(self):
        if not self.closed:
            self.page.runJavaScript("window.__dogscDrawState", self.poll)

    def wait_stamp(self, present):
        if self.closed:
            return
        sample = self.view.grab(QRect(0, 0, self.check_x + 2, 3)).toImage()
        if (sample.pixelColor(1, 1).rgba() == self.stamp.rgba()
                and sample.pixelColor(self.check_x, 1).rgba() == self.check_color.rgba()):
            if present:
                self.page.runJavaScript("window.__dogscPaintFence.remove();true",
                                        QWebEngineScript.ScriptWorldId.ApplicationWorld,
                                        lambda ok: self.wait_stamp(False))
                return
        elif not present:
            self.snapshot()
            return
        QTimer.singleShot(8, lambda: self.wait_stamp(present))

    def draw_title(self, time, setup=""):
        # Built-in Canvas pages have exactly one visual layer. Reading its
        # RGBA pixels bypasses Chromium's screen-compositor fence, retaining
        # the true source alpha and full native output resolution at any DPI.
        if not setup and not self.index:
            setup = """const read = id => JSON.parse(document.getElementById(id).textContent);
                dogsc.design(read('dogsc-design'), %s, {width:%s,height:%s}, '');
                dogsc.params(read('dogsc-params'));""" % (self.span,self.width,self.height)
        self.page.runJavaScript("""(() => {
            window.__titleReady = false;
            try {
              %s
              dogsc.seek(%s).then(() => {window.__titleReady = true;},
                () => {window.__titleReady = 'error';});
            } catch (_) { window.__titleReady='error'; }
            return true;
        })()""" % (setup,time),lambda _: self.read_title())

    def read_title(self, png_only=False):
        if self.closed:
            return
        # A movie needs straight RGBA, not an intermediate PNG. Chromium
        # already has the exact pixels at this pose. Qt's Python JS callback
        # converts an ArrayBuffer through UTF-8, corrupting arbitrary octets;
        # carry each byte as its own code point instead. Bound the IPC message
        # and keep the PNG path for stills, designers and very large canvases.
        direct = (self.live_pixels or not self.times) and not png_only and self.width*self.height <= 4096*2160
        transfer = """
            if (c.width === %d && c.height === %d) {
                let ctx = c.getContext('2d');
                // Repeated getImageData on the stage makes Chromium move it to
                // software. Keep a separate, same-size readback surface. Copy
                // replaces transparent pixels too, including a fully blank pose.
                if (%s && typeof OffscreenCanvas !== 'undefined') {
                    let dst = window.__dogscCopy;
                    if (!dst || dst.width !== c.width || dst.height !== c.height)
                        dst = window.__dogscCopy = new OffscreenCanvas(c.width,c.height);
                    ctx = dst.getContext('2d', {willReadFrequently:true});
                    ctx.globalCompositeOperation = 'copy';
                    ctx.drawImage(c,0,0);
                }
                const a = ctx.getImageData(0,0,c.width,c.height).data;
                // Most overlays leave transparent margins. Skip only complete
                // zero pixels; do not threshold the soft edge of a shadow.
                const words = new Uint32Array(a.buffer);
                let begin = 0, end = words.length;
                while (begin < end && !words[begin]) ++begin;
                while (end > begin && !words[end-1]) --end;
                const pos = n => (4*n).toString(16).padStart(8,'0');
                const chunks = ['raw:', pos(begin), pos(end)];
                for (let i=4*begin; i<4*end; i+=16384)
                    chunks.push(String.fromCharCode.apply(null,a.subarray(i,Math.min(i+16384,4*end))));
                return chunks.join('');
            }
        """ % (self.width,self.height,json.dumps(self.accelerated)) if direct else ""
        self.page.runJavaScript("""(() => {
            if (window.__titleReady!==true) return window.__titleReady;
            const c=document.getElementById('stage');
            %s
            return c.toDataURL("image/png").split(",")[1];
        })()""" % transfer,self.take_title)

    def take_title(self,raw):
        if self.closed:
            return
        if raw is False:
            QTimer.singleShot(2,self.read_title)
        elif isinstance(raw,str) and raw and raw!="error":
            self.timer.stop()
            if self.interactive and not raw.startswith("raw:"):
                self.send(png=raw)
            elif raw.startswith("raw:"):
                try:
                    size = self.width*self.height*4
                    offset = int(raw[4:12],16)
                    end = int(raw[12:20],16)
                    pixels = memoryview(raw.encode("latin-1"))[20:]
                    if not 0 <= offset <= end <= size or end-offset != len(pixels) or offset%4 or end%4:
                        raise ValueError()
                except ValueError:
                    self.timer.start(15000)
                    self.read_title(png_only=True)
                    return
                if self.live_pixels:
                    self.send(rgba=pixels, offset=offset)
                    return
                if len(pixels) == size:
                    image = QImage(pixels,self.width,self.height,QImage.Format.Format_RGBA8888)
                else:
                    image = QImage(self.width,self.height,QImage.Format.Format_RGBA8888)
                    image.fill(0)
                    image.bits()[offset:end] = pixels
                self.snapshot(image)
            else:
                self.snapshot(QImage.fromData(QByteArray.fromBase64(raw.encode("ascii")),"PNG"))
        else:
            self.fail("读取动效画面失败")

    def snapshot(self,image=None):
        if self.closed:
            return
        try:
            if image is None:
                image = self.view.grab().toImage()
            if image.isNull():
                raise ValueError("读取动效画面失败")
            if image.width() != self.width or image.height() != self.height:
                image = image.scaled(self.width, self.height, Qt.AspectRatioMode.IgnoreAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
            if self.interactive:
                buf = QBuffer()
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                if not image.save(buf, "PNG"):
                    raise OSError("动效预览保存失败")
                self.timer.stop()
                self.send(png=bytes(buf.data().toBase64()).decode("ascii"))
                return
            index = self.index
            self.index += 1
            pipelined = self.title_canvas and not self.times and self.index < self.frames
            if self.times:
                if not image.save(str(self.path / f"{index}.png"), "PNG"):
                    raise OSError("动效预览保存失败")
            else:
                if pipelined:
                    # Qt serializes the callbacks, so at most one frame can
                    # be in flight while PyAV encodes this one.
                    self.draw()
                image = image.convertToFormat(QImage.Format.Format_RGBA8888)
                import av
                import numpy as np
                pixels = np.frombuffer(image.constBits(), np.uint8).reshape(self.height, self.width, 4)
                frame = av.VideoFrame.from_numpy_buffer(pixels, format="rgba").reformat(format="argb")
                frame.time_base = 1 / self.rate
                frame.pts = index
                for packet in self.stream.encode(frame):
                    self.output.mux(packet)
            self.send(progress=self.index / self.frames)
            if self.index < self.frames:
                if not pipelined:
                    self.draw()
                return
            if not self.times:
                for packet in self.stream.encode(None):
                    self.output.mux(packet)
                self.output.close()
            self.send(done=True, frames=self.index)
            self.shutdown(0)
        except Exception as exc:
            self.fail(str(exc))

    def fail(self, message):
        if not self.closed:
            self.send(error=message)
            self.shutdown(1)

    def shutdown(self, code):
        self.closed = True
        self.timer.stop()
        self.page.triggerAction(QWebEnginePage.WebAction.Stop)
        self.view.close()
        self.view.deleteLater()
        QTimer.singleShot(30, lambda: self.app.exit(code))


def render(payload, send):
    scheme = QWebEngineUrlScheme(SCHEME)
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Path)
    QWebEngineUrlScheme.registerScheme(scheme)
    app = QApplication(["DogSC Motion"])
    app.setQuitOnLastWindowClosed(False)
    scene = Renderer(app, payload, send)
    QTimer.singleShot(0, scene.start)
    return app.exec()
