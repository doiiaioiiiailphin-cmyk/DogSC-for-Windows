"""Build a self-contained, read-only comparison index for the local DogSC QA captures.

Run from windows/ with python -B -X utf8 tools/visual_review.py. Images stay at
their original paths. No file requests, application launches or network calls
are required by the generator. The browser reads only sibling local files.
"""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import struct
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / ".build" / "audit"
VIEW = ROOT / "原版核对"
MAC = VIEW / "macOS-0.4.3-28"
CUTS = VIEW / "控件参数"
PAIRS = QA / "editor-pairs"
GROUPS = ("录制与设置", "编辑器控件", "素材与助手", "时间线", "导出", "助手指示")
SECTIONS = {
    "editor-parameters":"检查器与画布", "editor-programme":"全片设置", "editor-properties":"全片属性",
    "editor-properties-english":"全片属性", "editor-zoom":"缩放", "editor-shot-pace":"运镜节奏",
    "editor-pose":"屏幕 3D 姿态", "editor-perspective":"屏幕 3D", "editor-layer-detail":"图层",
    "editor-title-detail":"标题", "editor-cue-sound":"字幕与音频", "editor-audio-options":"声音选项",
    "editor-motion-inspector":"动效元素", "editor-effect-coverage":"画面效果", "editor-pointer":"鼠标指针",
    "editor-keys":"按键提示", "editor-attributes":"粘贴属性", "editor-open-cards":"开场效果",
    "AgentTimelineViews":"助手指针", "AssistantHistoryViews":"助手历史", "AssistantViews":"助手对话",
    "editor-library":"素材库", "editor-media-detail":"素材预览", "editor-media-folders":"素材文件夹",
    "editor-english":"素材库", "editor-soundroom":"配乐与音效", "editor-caption-style":"字幕样式",
    "editor-titles":"标题库", "gesture-smoke":"基础手势", "fold-group":"轨道折叠与多选",
    "select-range":"范围选择", "overview":"时间线全览", "track-states":"轨道状态与菜单",
    "export":"导出设置", "delivery":"导出任务",
}
TITLES = {
    "overview":"概览", "base":"初始状态", "home":"首页", "video":"视频设置", "hevc":"HEVC 编码",
    "preferences":"导出偏好", "preferences-draft":"调整导出偏好", "preferences-reset":"恢复导出偏好",
    "preview":"视频预览", "sound-only":"仅导出声音", "rename":"修改文件名", "starting":"正在导出",
    "completed":"导出完成", "rate":"片段变速", "rate-menu":"变速二级菜单", "restored":"还原速度",
    "freeze-selected":"选中定格片段", "before-audio":"分离原声前", "detached":"已分离原声",
    "audio-menu":"音频轨菜单", "audio-muted":"音频轨静音", "audio-menu-muted":"静音后的音频轨菜单",
    "hide-subtitle":"隐藏字幕轨", "hidden-menu":"显示轨道菜单", "wave":"波形", "film":"缩略图",
    "lock-captions":"锁定字幕轨", "locked-click":"点按锁定轨道", "unlock-captions":"解锁字幕轨",
    "lock-picture":"锁定画面轨", "unlock-picture":"解锁画面轨", "selected":"选中片段",
    "preview-menu":"预渲染菜单", "preview-start":"开始预渲染", "preview-working":"预渲染进度",
    "preview-done":"完成预渲染", "preview-after":"预渲染后菜单", "fold":"折叠", "unfold":"展开",
    "collapse":"收起左栏", "narrow-seek":"窄栏定位", "restore":"恢复", "pan":"平移",
    "resize-trailing":"调整右边界", "resize-leading":"调整左边界", "drag-folded":"在折叠状态拖动",
    "click-folded":"点按折叠轨", "range-context":"范围右键菜单", "marquee-menu":"框选菜单",
    "multi-menu":"多选菜单", "group-menu":"组合菜单", "group-empty":"组合取消选中",
    "settings-general":"通用", "settings-overview":"设置首页", "settings-overview-dark":"设置首页",
    "settings-editor":"编辑器", "settings-ai":"AI 助手", "settings-permissions":"权限",
    "settings-shortcuts":"快捷键", "settings-about":"关于", "settings-recording":"录制",
    "settings-support":"赞赏", "welcome-home":"欢迎页", "welcome-home-dark":"欢迎页",
    "welcome-permissions":"授权", "welcome-guide-home":"首次使用", "bar-recording":"正在录制",
    "bar-paused":"已暂停", "bar-region":"自选区域", "bar-window":"单个窗口", "bar-display":"屏幕",
    "bar-device":"设备", "bar-camera":"摄像头", "camera-studio":"人像录制", "camera-studio-settings":"相机设置",
    "confirm-discard":"放弃录制", "confirm-restart":"重新录制", "microphone-interruption":"麦克风中断",
    "primary":"主画面", "cursor":"光标", "subtitle":"字幕", "title":"标题", "source":"来源",
    "target":"目标", "groups":"分组", "incompatible":"不兼容的属性", "canvas":"画布", "mockup":"设备外框",
    "keyboard":"按键提示", "sound":"声音", "opening":"开场", "effects":"画面效果", "manual":"手动",
    "expanded":"展开", "timing":"时长", "transition":"过渡", "tracking":"跟随", "push":"缓推",
    "pull":"拉远", "hold":"定格放大", "3d":"屏幕 3D", "insert":"插入", "inline":"内嵌",
    "lower":"下部", "top":"顶部", "detail":"详情", "hidden":"隐藏", "context":"右键菜单",
    "focus":"焦点", "empty":"空状态", "setup":"设置", "still":"静帧", "position":"位置",
}
WORDS = {
    "about":"关于", "above":"上方", "access":"访问", "add":"添加", "adjust":"调整", "adjusted":"已调整",
    "again":"再次", "ai":"AI", "all":"全部", "alternate":"切换", "app":"应用", "apply":"应用", "area":"区域",
    "as":"改为", "aspect":"比例", "asset":"素材", "assets":"素材", "audio":"音频", "audios":"音频",
    "back":"返回", "background":"背景", "badge":"标记", "bar":"录制条", "batch":"批量", "beauty":"美颜",
    "blur":"模糊", "bottom":"底部", "cache":"缓存", "camera":"摄像头", "cancel":"取消", "captions":"字幕",
    "change":"更改", "checking":"检查", "circle":"圆形", "clear":"清除", "click":"点击", "clip":"片段",
    "close":"关闭", "closed":"已关闭", "color":"颜色", "combined":"合并选择", "compare":"对比", "confirm":"确认",
    "confirmed":"已确认", "connecting":"连接中", "copy":"拷贝", "correction":"校正", "countdown":"倒计时",
    "crt":"CRT", "cue":"字幕", "cues":"字幕", "cursor":"光标", "cut":"剪切", "dark":"深色", "deleted":"已删除",
    "depth":"景深", "destination":"保存位置", "device":"设备", "devices":"设备列表", "direction":"方向",
    "disconnected":"已断开", "display":"屏幕", "drag":"拖动", "dragging":"拖动中", "duck":"闪避",
    "dynamic":"动态", "edges":"边缘", "edit":"编辑", "editor":"编辑器", "effect":"效果", "effects":"效果",
    "empty":"空状态", "en":"英文", "end":"末尾", "error":"错误", "escape":"取消", "expand":"展开",
    "expanded":"展开", "extend":"扩展", "extra":"更多", "failed":"失败", "false":"关闭", "feedback":"反馈",
    "file":"文件", "filled":"已填写", "film":"胶片", "filter":"筛选", "finish":"完成", "finishing":"收尾",
    "first":"首项", "fit":"适合", "five":"五", "focus":"焦点", "fold":"收起", "folded":"已折叠",
    "folder":"文件夹", "folders":"文件夹", "follow":"跟随", "font":"字体", "four":"四", "frame":"边框",
    "free":"自由", "freeze":"定格", "front":"正面", "fx":"效果", "gap":"间隙", "general":"通用", "grid":"网格",
    "head":"播放头", "headline":"大标题", "hidden":"已隐藏", "highlight":"高亮", "history":"历史",
    "hold":"定格放大", "home":"首页", "hour":"小时", "hover":"悬停", "idle":"空闲", "image":"图片",
    "images":"图片", "in":"入点", "inactive":"未启用", "inline":"内嵌", "insert":"插入", "inspect":"查看",
    "inspector":"检查器", "issue":"问题", "items":"条目", "join":"合并", "keyboard":"按键提示", "language":"语言",
    "large":"大图", "layer":"图层", "layers":"图层", "layout":"布局", "leave":"离开", "left":"左侧",
    "library":"素材库", "light":"浅色", "linear":"线性", "link":"锁定", "list":"列表", "listen":"倾听",
    "listening":"等待输入", "lit":"点亮", "live":"实时", "locked":"已锁定", "long":"长时间", "lost":"已断开",
    "low":"低", "lower":"下部", "macro":"微距", "magnify":"放大", "manage":"管理", "manual":"手动",
    "many":"多项", "mark":"标记", "marquee":"框选", "mask":"遮罩", "match":"匹配", "media":"素材", "memo":"备忘",
    "menu":"菜单", "messages":"消息", "microphone":"麦克风", "middle":"中间", "mini":"紧凑模式", "minute":"分钟",
    "mockup":"设备外框", "more":"更多", "motion":"动效", "motions":"动效", "mouse":"鼠标", "move":"移动",
    "movement":"运镜", "multi":"多选", "music":"音乐", "muted":"静音", "narrow":"窄栏", "next":"下一项",
    "no":"无", "none":"未选择", "off":"关闭", "on":"开启", "one":"一", "open":"打开", "opening":"开场",
    "options":"选项", "original":"原始", "out":"出点", "outside":"外部", "over":"悬停", "override":"单独设置",
    "overview":"概览", "owner":"所属窗口", "pan":"平移", "paused":"已暂停", "permissions":"权限",
    "pickers":"选择器", "placement":"放置", "plain":"默认", "play":"播放", "playing":"播放中", "position":"位置",
    "prepare":"准备", "preview":"预览", "previous":"上一项", "programme":"全片", "project":"工程",
    "prompt":"提示", "prompter":"提词器", "pull":"拉远", "puppy":"小狗", "quality":"画质", "range":"范围",
    "ready":"就绪", "recent":"最近", "recorder":"录制", "recording":"录制", "recordings":"录制素材",
    "reduce":"缩小", "refold":"再次折叠", "region":"区域", "remove":"移除", "removed":"已移除", "rename":"重命名",
    "reopen":"重新打开", "reopening":"重新打开中", "reset":"重置", "resize":"调整大小", "resolution":"分辨率",
    "rest":"初始姿态", "restore":"恢复", "restored":"已恢复", "resume":"继续", "retrying":"重试中",
    "return":"返回", "review":"回看", "right":"右侧", "rounded":"圆角", "ruler":"标尺", "saved":"已保存",
    "saving":"保存中", "scale":"缩放", "screen":"画面", "scroll":"滚动", "scrub":"拖动定位", "search":"搜索",
    "second":"第二项", "secure":"安全输入", "seek":"定位", "selected":"选中", "serif":"衬线", "settings":"设置",
    "settled":"完成", "shape":"形状", "shelf":"素材架", "shift":"Shift", "short":"短", "shortcuts":"快捷键",
    "shots":"镜头", "single":"单选", "six":"六", "skim":"悬停预览", "slide":"滑入", "slider":"滑块",
    "sliders":"滑块", "slow":"慢速", "small":"小图", "smooth":"平滑", "sound":"声音", "source":"来源",
    "split":"分割", "spot":"局部", "spotlight":"聚光", "square":"方形", "start":"开始", "step":"步骤",
    "sticker":"贴纸", "still":"静帧", "studio":"工作室", "style":"样式", "subtitle":"字幕", "suggestion":"建议",
    "suggestions":"建议", "switch":"切换", "system":"系统", "tail":"尾部", "tap":"点按", "target":"目标",
    "ten":"十", "text":"文字", "three":"三", "timeline":"时间线", "timing":"时长", "title":"标题",
    "titles":"标题", "toggle":"切换", "top":"顶部", "tour":"引导", "track":"轨道", "transition":"过渡",
    "trashed":"已移入回收站", "triptych":"三联画", "true":"开启", "twelve":"十二", "two":"二", "typed":"已输入",
    "typing":"输入", "unavailable":"不可用", "undo":"撤销", "unfold":"展开", "untitled":"未命名",
    "update":"更新", "upper":"上部", "video":"视频", "videos":"视频", "viewer":"监视器", "visible":"可见",
    "voice":"旁白", "volume":"音量", "wave":"波形", "welcome":"欢迎页", "window":"窗口", "zero":"零",
    "zh":"中文", "zoom":"缩放",
}


def short_title(name):
    raw = re.sub(r"(^|-)(?:zh-Hans|zh|en)-(?:light|dark)(?:-|$)", r"\1", name)
    raw = re.sub(r"^(?:light|dark)-", "", raw).strip("-")
    raw = re.sub(r"^quick-(?:pose|layer|motion)-", "", raw)
    if raw in TITLES:
        return TITLES[raw]
    words = []
    for part in raw.split("-"):
        word = WORDS.get(part, part)
        if not words or word != words[-1]:
            words.append(word)
    return " ".join(words)


def read(file):
    return json.loads(file.read_bytes())


@lru_cache(None)
def archive(file):
    """Use a retained original only when its identity matches the test capture."""
    file = Path(file)
    if not file.is_relative_to(QA / "runs"):
        return file
    run, origin, *suffix = file.relative_to(QA / "runs").parts
    saved = MAC / run / "原图" / Path(*suffix)
    if origin == "dogsc-native" and saved.is_file() and saved.stat().st_size == file.stat().st_size:
        if fingerprint(saved) == fingerprint(file):
            return saved
    return file


@lru_cache(None)
def fingerprint(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@lru_cache(None)
def size(file):
    with file.open("rb") as stream:
        header = stream.read(24)
    if header[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"Unexpected capture format in {file}")
    return list(struct.unpack(">II", header[16:24]))


@lru_cache(None)
def url(file):
    import os
    file = file.resolve(strict=True)
    if not file.is_relative_to(ROOT):
        raise ValueError(f"Capture outside this workspace: {file}")
    return quote(Path(os.path.relpath(file,VIEW)).as_posix(), safe="/.-_~")


def frame(x=0, y=0, width=0, height=0):
    return [int(v) if v == int(v) else round(v,4) for v in (x,y,width,height)]


def union(rects, margin=0, bounds=None):
    left = min(r[0] for r in rects) - margin
    top = min(r[1] for r in rects) - margin
    right = max(r[0]+r[2] for r in rects) + margin
    bottom = max(r[1]+r[3] for r in rects) + margin
    if bounds:
        x,y,w,h = bounds
        left,top,right,bottom = max(left,x), max(top,y), min(right,x+w), min(bottom,y+h)
    return frame(left,top,right-left,bottom-top)


def layer(file, at=(0,0), dims=None):
    file = archive(Path(file))
    width,height = size(file)
    return [url(file), *frame(*at,*(dims or [width,height]))]


def side(parts, focus=None, whole=None, *, primary=0, sparse=False):
    bounds = whole or union([p[1:] for p in parts])
    area = focus or bounds
    if min(*bounds[2:],*area[2:]) <= 0:
        raise ValueError(f"Bad viewport {area} in {parts!r}")
    record = dict(layers=parts, full=frame(*bounds), crop=frame(*area))
    if primary:
        record["main"] = primary
    if sparse:
        record["sparse"] = True
    return record


def sheet_view(group,theme,state,original,placement,parent_frame):
    """Preserve the sheet and host from the same observed state."""
    suffix="-final" if group=="export" else ""
    directory=PAIRS/f"review-host-{group}-{theme}{suffix}"
    details=directory/f"{state}-host.json"
    if details.is_file():
        meta=read(details)
        paper=read(directory/f"{state}.json")
        host=directory/f"{state}-host.png"
        base=directory/f"{state}.png"
        frame0=paper.get("box") or paper.get("bounds")
        if (not meta["ownerContainsPopup"] and frame0==placement and
                meta["ownerSize"]==parent_frame[2:] and meta["ownerSize"]==size(host) and
                meta["ownerSHA"]==fingerprint(host) and meta["popupSHA"]==fingerprint(base)):
            current=meta["popupSHA"]==fingerprint(original)
            # The final export retake has the live modal backdrop and an
            # independent file button. Never attach a popup from a different
            # export run when the live progress or elapsed time has changed.
            dynamic=group=="export" and meta.get("modal")==(
                not state.startswith("preferences"))
            if current or dynamic:
                popup=original if current else base
                result=side([layer(host),layer(popup,placement[:2])],placement,parent_frame,primary=1)
                if not current:
                    result["simultaneous"]=True
                return result
    return side([layer(original,placement[:2])],placement,parent_frame,sparse=True)


def recorder_section(state):
    if state.startswith("menu-"):
        return "录制条菜单"
    for stem,title in (("settings","设置"),("welcome","欢迎与引导"),("bar","录制条"),
                       ("area","区域选择"),("camera-studio","摄像头工作室"),("camera","摄像头"),
                       ("device","设备"),("display","显示器"),("memo","备忘"),("prompter","提词器"),
                       ("review","录制回看"),("tour","使用引导"),("quality","录制质量")):
        if state.startswith(stem+"-") or state == stem:
            return title
    return "录制弹窗"


def keywords(controls):
    words = []
    for item in controls:
        source = item.get("mac",item)
        if not source: continue
        for key in ("name","label","help","identifier","id","text"):
            word = source.get(key)
            if isinstance(word,str) and word.strip() and len(word)<=54 and not re.search(r"[/\\]{2}|[A-Za-z]:[/\\]",word):
                words.append(word.strip())
    return " ".join(dict.fromkeys(words))[:1200]


class Catalog:
    def __init__(self):
        self.rows = []
        self.ids = Counter()
        self.sources = []

    def add(self, group, section, name, theme, lang, run, mac, win, *,
            title=None, search="", note="", popup=False, original=""):
        prefix = "-".join((str(run),section,name))
        self.ids[prefix] += 1
        stable = prefix if self.ids[prefix] == 1 else prefix+"-"+str(self.ids[prefix])
        row = dict(id=stable,category=GROUPS[group],section=section,name=name,
                   title=title or short_title(name),theme=theme,
                   lang="en" if str(lang).lower().startswith("en") else "zh",
                   run=str(run),mac=mac,win=win)
        for key, value in (("search",search),("note",note),("original",original)):
            if value: row[key] = value
        if popup: row["popup"] = True
        self.rows.append(row)

    def controls(self):
        doc=read(CUTS/"差异.json")
        self.sources.append(["控件参数",len(doc["scenes"])])
        for row in doc["scenes"]:
            original=MAC/row["png"]
            windows=CUTS/row["windows"]
            scene=Path(row["png"]).parts[2]
            agent=scene=="AgentTimelineViews"
            isolated=bool(row.get("isolated"))
            left,right=row["macPane"],row["winPane"]
            note=""
            if agent:
                # Both the 1x and the 2x views are specified in logical points.
                dims=left[2:]
                mac=side([layer(original,dims=dims)])
                win=side([layer(windows,dims=right[2:])])
                note="透明图层按实际点尺寸显示。原图保留采样倍率。"
            else:
                mac=side([layer(original)],left)
                if isolated:
                    win=sheet_view("attributes",row["theme"],row["file"],windows,right,mac["full"])
                    if not win.get("sparse"):
                        note="全窗口按实测位置放置弹窗。弹窗原图与整窗复拍中的独立弹窗 SHA-256 相同。"
                else:
                    win=side([layer(windows)],right)
            self.add(5 if agent else 1, SECTIONS.get(scene,scene),row["state"],
                     row["theme"],row["language"],row["run"],mac,win,
                     search=keywords(row["controls"]),note=note,
                     popup=isolated or row["state"].endswith("-list"),original=scene)

    def recorder(self):
        path=max((file for file in QA.glob("recorder-catalog-*.json")
                  if re.fullmatch(r"recorder-catalog-\d{8}T\d{6,}Z\.json",file.name)),
                 key=lambda f:f.name)
        items=read(path)["snapshots"]
        self.sources.append([path.name,len(items)])
        rows={(r["group"],r["state"]):r for r in items}
        # recorder_pair captures these pages immediately before their popup.
        settings_owners={
            "settings-editor-cache-menu":"settings-editor-cache",
            "settings-editor-resolution-menu":"settings-editor",
            "settings-language-menu":"settings-general",
            "settings-microphone-menu":"settings-recording",
            "settings-recording-shape-menu":"settings-recording",
            "settings-support":"settings-about",
        }

        def owners(r):
            name,group=r["state"],r["group"]
            if name.endswith("-owner"):
                return
            if name in settings_owners:
                return rows[group,settings_owners[name]]
            prefix=name.split("-")
            while prefix:
                owner=rows.get((group,"-".join(prefix)+"-owner"))
                if owner and owner["source_windows"]==r["source_windows"]:
                    return owner
                prefix.pop()

        def display(row,owner,native):
            file="native_file" if native else "windows_file"
            def box(item):
                rect=item["windows_box"]
                if native:
                    return [a-b for a,b in zip(rect,item["window_delta"])]
                return rect
            extent=box(row)
            img=QA/row[file]
            ox,oy=row["pixels"]["mac_offset"] if native else (0,0)
            xy=extent[0]-ox,extent[1]-oy
            parts=[]
            if owner and not (ox or oy):
                parts.append(layer(QA/owner[file],box(owner)[:2]))
            parts.append(layer(img,xy))
            # Native screenshots of the six Settings popups already contain
            # their parent. The Windows popup has transparent surroundings.
            focus=frame(*extent[:2],*(row["pixels"]["mac_size"] if native else size(img)))
            return side(parts,focus,primary=len(parts)-1)

        for row in items:
            name=row["state"]
            owner=owners(row)
            mac=display(row,owner,True)
            win=display(row,owner,False)
            note=""
            if owner:
                # Keep the owner in the same place on both canvases, even
                # if the native and Windows popups opened on opposite sides.
                offsets=[]
                for side0 in (mac,win):
                    _,ox,oy,*_=side0["layers"][0]
                    x,y,w,h=side0["full"]
                    offsets.append([x-ox,y-oy,w,h])
                dx,dy,w,h=union(offsets)
                for side0 in (mac,win):
                    _,ox,oy,*_=side0["layers"][0]
                    side0["full"]=frame(ox+dx,oy+dy,w,h)
                note="全窗口模式对齐所属窗口，弹窗保留各自的实测位置。"
                if name in ("menu-display-destination","menu-region-destination") and offsets[0][1]<0<=offsets[1][1]:
                    note="采集时 macOS 可用高度为 971 点，Windows 为 1080 点。弹窗分别向上、向下展开。"
                if name=="menu-window-destination" and mac["crop"][3]-win["crop"][3]==53:
                    note="macOS 的“打开录屏权限设置”占 53 点，Windows 没有对应的系统设置项。"
            theme,lang=row["theme"],row["language"]
            # RecorderPickers.recordingNotices explicitly switches its own
            # language and colour scheme for these three shots within each run.
            if re.fullmatch("quality-(en|zh)-(light|dark)",name):
                _,lang,theme=name.split("-")
                note="此画面使用单独的显示语言和主题。采集组为 "+row["group"]+"。"
            self.add(0,recorder_section(name),name,theme,lang,
                     Path(row["native_file"]).parts[1],mac,win,
                     search=keywords(row["controls"]),note=note,popup=bool(owner),
                     original=row["native_state"])

    def media(self):
        items=read(QA/"library-pages.json")
        self.sources.append(["素材与助手",len(items)])
        for row in items:
            name=row["id"]
            path=Path(row["mac"])
            key=path.parts[3]
            focus=row["rect"]
            native=QA/path
            windows=QA/row["windows"]
            mac=side([layer(native)],focus)
            win=side([layer(windows)],focus)
            self.add(2,SECTIONS.get(key,key),name,
                     "dark" if "dark" in name.split("-") else "light",
                     "en" if "en" in name.split("-") else "zh",
                     path.parts[1],mac,win,popup=windows.name.endswith("-full.png"),original=key)

    def canvas_tools(self):
        file=QA/"quick-pages.json"
        if not file.exists():
            return
        names={"editor-pose":"屏幕 3D 工具条","editor-layer-detail":"图层工具条",
               "editor-motion-inspector":"动效工具条"}
        items=read(file)
        self.sources.append(["画布工具条",len(items)])
        for row in items:
            original=Path(row["mac"])
            scene=original.parts[3]
            key=row["id"]
            mac=side([layer(QA/original)],row["rect"])
            win=side([layer(QA/row["windows"])],row["rect"])
            self.add(1,names.get(scene,"画布工具条"),key,
                     row.get("theme","dark" if "dark" in key.split("-") else "light"),
                     row.get("lang","en" if "en" in key.split("-") else "zh"),
                     original.parts[1],mac,win,original=scene)

    def inspector_pages(self):
        file=QA/"extra-pages.json"
        if not file.exists():
            return
        rows=read(file)
        context=sum(bool(row.get("timeline")) for row in rows)
        self.sources.append(["片段、摄像头、工具栏与引导",len(rows)-context])
        if context:
            self.sources.append(["时间线右键菜单与后续操作",context])

        def pane(layers, area):
            parts=[]
            for part in layers:
                path=QA/part["file"]
                if fingerprint(path)!=part["sha256"] or size(path)!=part["rect"][2:]:
                    raise ValueError(f"Recapture the paired owner/child and run review_extra.py: {path}")
                parts.append(layer(path,part["rect"][:2]))
            return side(parts,area,primary=len(parts)-1)

        for row in rows:
            self.add(3 if row.get("timeline") else 1,row["section"],row["name"],row["theme"],row.get("lang","zh"),row["run"],
                     pane(row["mac"],row["macRect"]),pane(row["windows"],row["winRect"]),
                     title=row["title"],popup=row.get("popup",False),original=row["source"],
                     search=row.get("search",""),note=row.get("note",""))

    def timeline(self):
        states=read(QA/"timeline-states-v8-results.json")
        drills=read(QA/"timeline-drills-audit.json")
        start=len(self.rows)
        for batch in [*states["runs"],*drills["tests"]]:
            scene=batch.get("scene","track-states")
            theme=batch["theme"]
            run=batch.get("run",batch.get("officialRun"))
            window=PAIRS/batch.get("windowsGroup",batch.get("windowsDirectory"))
            raw=QA/"runs"/str(run)/"dogsc-native"/("editor-"+scene)
            for row in batch.get("cases",batch.get("rows")):
                files=row.get("sources",row.get("images"))
                if not files:
                    continue
                name=row["shot"]
                file=window/files["windows"]
                geometry=read(file.with_name(file.stem+"-track.json"))
                base=raw/files["mac"]
                whole=[0,0,*size(base)]
                native_y=row.get("originalY",row.get("mac",{}).get("top"))
                right_y=geometry["rect"][1]
                def tracks(top):
                    return [0,top-44,whole[2],whole[3]-top+44]
                # The Mac capture already includes its menu. Qt stores the
                # window and every nested popup in separate source files.
                winparts=[layer(file)]
                popups=geometry["menus"]
                for popup in popups:
                    img=window/popup["name"]
                    if size(img)!=popup["bounds"][2:]:
                        raise ValueError(f"Popup bounds do not describe {img}")
                    winparts.append(layer(img,popup["bounds"][:2]))
                if popups:
                    rects=[p["bounds"] for p in popups]
                    context=union(rects,40,whole)
                    left=right=context
                else:
                    left,right=tracks(native_y),tracks(right_y)
                mac=side([layer(base)],left)
                win=side(winparts,right)
                note=""
                if name=="preview-working" and theme=="dark":
                    note="原版截图时预渲染已经完成，Windows 截图在首段写入时。"
                elif name=="preview-start":
                    note="原版抓拍时菜单正在关闭。"
                elif row.get("observation")=="no observed change":
                    note="原版执行此步后画面未出现可见变化。"
                elif row.get("observation")=="baseline":
                    note="该组的初始画面。"
                labels=keywords([item for popup in popups for item in popup["items"]])
                self.add(3,SECTIONS.get(scene,scene),name,theme,"zh",run,mac,win,
                         search=(row.get("action","")+" "+labels).strip(),
                         note=note,popup=bool(popups),original=scene)
        self.sources.append(["时间线",len(self.rows)-start])

    def exports(self):
        start=len(self.rows)
        for theme,subjects in {
            "light":{"export":"52580219117","delivery":"52581607124"},
            "dark":{"export":"52706703079","delivery":"52706708894"},
        }.items():
            win=PAIRS/f"export-visible-{theme}-v8"
            for scene,run in subjects.items():
                raw=QA/"runs"/run/"dogsc-native"/("editor-"+scene)
                names=(("preferences","preferences-draft","preferences-reset","video","preview","hevc")
                       if scene=="export" else ("sound-only","rename","starting","completed"))
                for name in names:
                    data=read(raw/f"{name}.json")["windows"]
                    host=next(w for w in data if w["box"][2:]==[1920,971])
                    dialog=next(w for w in data if w is not host)
                    x,y,w,h=dialog["box"]
                    hx,hy,hw,hh=host["box"]
                    crop=frame(x-hx,y-hy,w,h)
                    actual=read(win/f"{name}.json")
                    local=actual["box"]
                    if size(win/f"{name}.png")!=local[2:]:
                        raise ValueError(f"{theme} {name}: stale Windows capture")
                    mac=side([layer(raw/host["file"])],crop)
                    windows=sheet_view("export",theme,name,win/f"{name}.png",local,[0,0,hw,hh])
                    note="全窗口按实测位置放置弹窗。" if not windows.get("sparse") else ""
                    if name in ("starting","completed"):
                        note="使用同一合成片。两台机器的导出耗时与文件大小随编码器变化。"
                    if name=="completed":
                        note+="文件管理器分别为 Finder 和资源管理器。"
                    if windows.get("simultaneous"):
                        note+=" Windows 弹窗和主窗口取自本次同步复拍。"
                    self.add(4,SECTIONS[scene],name,theme,"zh",run,mac,windows,
                             note=note,popup=True,original="editor-"+scene)
        self.sources.append(["导出",len(self.rows)-start])

    def build(self):
        self.controls()
        self.recorder()
        self.media()
        self.canvas_tools()
        self.inspector_pages()
        self.timeline()
        self.exports()
        rank={group:i for i,group in enumerate(GROUPS)}
        self.rows.sort(key=lambda row:(rank[row["category"]],0 if row["name"].startswith("welcome-") else 1,
                                       0 if row["name"]=="welcome-home" else 1))
        ids={r["id"] for r in self.rows}
        if len(ids)!=len(self.rows):
            raise ValueError("Non-unique state identifier")
        return dict(version="0.4.3",build=28,groups=GROUPS,sources=self.sources,rows=self.rows)


def main():
    result=Catalog().build()
    js="window.DOGSC_REVIEW="+json.dumps(result,ensure_ascii=False,separators=(",",":"))+";\n"
    html=Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    VIEW.mkdir(exist_ok=True)
    (VIEW/"并排.js").write_text(js,encoding="utf8")
    (VIEW/"并排核对.html").write_text(html,encoding="utf8")
    print(f'{len(result["rows"])} pairs')
    for name,count in result["sources"]:
        print(name,count)


if __name__=="__main__":
    main()

