"""Numbered speech tokens, caption alignment and review pages."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from copy import deepcopy
from uuid import uuid4
import re

from ._evidence import (bounds, caption, check, flag, index, interval, isolated_sounds,
                        lexical, number, raw_text, review_pairs, rows, screen_review,
                        spoken, spoken_units, words_in)
from .local import SpeechError


_SOUND = r"[啊呃嗯哦噢唉诶欸]"
_FILLER = re.compile(
    r"""([“‘「『"']\s*"""+_SOUND+r"""+\s*[”’」』"']|"""+_SOUND+
    r"+\s*[!！]+|哇哦|吟哦|哦姆|哦豁|嗯哼|呃逆|啊[哈呀哟唷Qq这]|天[啊呐]|唉声叹气|欸乃)|"+_SOUND)
_FILTER = re.compile(
    r"([他她它]\s*妈\s*的|特\s*么\s*的|(?<![a-z0-9])tmd(?![a-z0-9]))|"
    r"操\s*你\s*妈|傻\s*逼|狗\s*屎|屎(?!\s*壳\s*郎)|我\s*操(?=\s*(?:[，,。！？!?；;]|$))|"
    r"(?<![a-z0-9])(?:motherfuck(?:er|ing)|fuck(?:s|ed|ing)?|bullshit|shit(?:ty)?|asshole|bitch)(?![a-z0-9])",
    re.I)


def _replace_tokens(tokens, pattern, replacement):
    """Replace across token boundaries without changing a single word ID."""
    offsets = [0]
    for token in tokens:
        offsets.append(offsets[-1]+len(token))
    changed = list(tokens)
    for match in reversed(list(pattern.finditer("".join(tokens)))):
        value = replacement(match)
        if value is None:
            continue
        a,b = match.span()
        first,last = bisect_right(offsets,a)-1,bisect_left(offsets,b)-1
        for i in range(first,last+1):
            x,y = max(0,a-offsets[i]),max(0,b-offsets[i])
            changed[i] = changed[i][:x]+(value if i==first else "")+changed[i][y:]
    return changed


def _cleanup(tokens):
    cleaned = _replace_tokens(tokens,_FILLER,lambda m:None if m[1] else "")
    return _replace_tokens(cleaned,_FILTER,lambda m:"TM" if m[1] else " ")


def _display(text,reference):
    # Corrections and translations cannot turn a version number into a date.
    for literal in re.findall(r"(?<!\d)\d+(?:\.\d+)+(?!\d)",reference):
        pattern = r"\s*(?:\.|点|point)\s*".join(literal.split("."))
        text = re.sub(r"(?<!\d)"+pattern+r"(?!\d)",literal,text,flags=re.I)
    text = _FILTER.sub(lambda m:"TM" if m[1] else " ",text)
    text = re.sub(r"(?<!\d)[，,]|[，,](?!\d)"," ",text)
    text = re.sub(r"[。！？!?；;：:…\.]+\s*$","",text)
    return " ".join(text.split())


class Transcript:
    def __init__(self, audio, recognition, source, language, cancel):
        self.audio = audio
        self.duration = audio.duration
        self.id = uuid4().hex
        self.source,self.language = source,language
        self.words,self.phrases = [],[]
        self.detected = recognition.get("language","")
        for row in recognition.get("transcribe",[]):
            check(cancel)
            begin = len(self.words)
            tokens = row.get("words") or [(row["start"],row["end"],row["text"])]
            for a,b,token in tokens:
                if not token or not str(token).strip():
                    continue
                a = max(0.,number(a,"word start"),self.words[-1]["s"] if self.words else 0.)
                b = min(self.duration,max(a,number(b,"word end")))
                if a>=self.duration:
                    continue
                self.words.append(dict(i=len(self.words),s=a,e=b,t=str(token)))
            if len(self.words)>begin:
                self.phrases.append(self.unit(begin,len(self.words)-1))
        self.starts = [w["s"] for w in self.words]
        self.breaks,self.slips,self.low,self.edits,self.adjustments = [],[],[],[],[]
        self.units,self.edges = [],{}
        self._annotate(cancel)

    def unit(self,first,last):
        tokens = self.words[first:last+1]
        return {"from":first,"to":last,"text":raw_text(tokens),
                "start":tokens[0]["s"],"end":max(w["e"] for w in tokens)}

    def _annotate(self,cancel):
        clean = _cleanup([w["t"] for w in self.words])
        previous = None
        for i,(word,text) in enumerate(zip(self.words,clean)):
            if i%400==0:
                check(cancel)
            if text!=word["t"]:
                word["captionText"] = text
            s,e = word["s"],word["e"]
            x,y = self.audio.refined(s,e)
            if x!=s:
                word["captionStart"] = x
            if y!=e:
                word["captionEnd"] = y
            if (x,y)!=(s,e):
                self.adjustments.append(dict(i=i,recognizerStart=s,recognizerEnd=e,start=x,end=y,basis="low_energy"))
            if not spoken(text):
                continue
            if self.audio.energy(s,e)<-55:
                self.low.append(i)
            if self.audio.edit(x+.015,y-.015):
                self.slips.append(i)
            if previous is not None:
                end = bounds(previous)[1]
                edit = self.audio.edit(end-.02,x+.02)
                if edit:
                    self.edits.append(dict(beforeWord=i,skippedSourceSeconds=round(edit[1],3)))
                    self.edges[i]=dict(beforeWord=i,evidence="existing_edit",
                                       suggestedAfterLeft=edit[0],suggestedBeforeRight=edit[0])
                start_id=max(0,bisect_right(self.audio.group_starts,end)-1)
                end_id=bisect_left(self.audio.group_starts,x)
                gaps=self.audio.groups[start_id:end_id]
                if gaps:
                    gap = max(gaps,key=lambda g:min(x,g.end)-max(end,g.start))
                    length = min(x,gap.end)-max(end,gap.start)
                    if length>=(.22 if edit else .4)-1e-6:
                        self.breaks.append(i)
                    if length>=.04-1e-6 and not edit:
                        self.edges[i]=dict(beforeWord=i,evidence="low_energy",
                                           suggestedAfterLeft=round(max(end,gap.start)+.02,6),
                                           suggestedBeforeRight=round(min(x,gap.end)-.02,6))
            previous = word
        start = 0
        boundaries = set(self.breaks)|set(self.edges)
        for i,w in enumerate(self.words):
            if i>start and (i in boundaries or i-start>=24 or w["e"]-self.words[start]["s"]>=7):
                self.units.append(self.unit(start,i-1))
                start=i
            if re.search(r"""[。？！!?.…]+[’”"』)\]]*$""",w["t"].strip()):
                self.units.append(self.unit(start,i))
                start=i+1
        if start<len(self.words):
            self.units.append(self.unit(start,len(self.words)-1))

    def alignment(self,first,stop):
        def inside(values):
            return [v for v in values if first<=v<stop]
        return dict(breakBeforeWords=inside(self.breaks),unresolvedCrossingWords=inside(self.slips),
                    mostlyLowEnergyWords=inside(self.low),
                    editedJoins=[x for x in self.edits if first<=x["beforeWord"]<stop],
                    adjustments=[x for x in self.adjustments if first<=x["i"]<stop])

    def captions(self,params,fps):
        size = len(self.words)
        first = index(params.get("fromWord",0),max(1,size),"fromWord")
        stop = min(first+180,size) if "fromWord" in params else size
        result = dict(analysisId=self.id,wordCount=size,videoFrameRate=fps,
                      speechInput=self.source,language=self.detected,
                      subtitleAlignment=self.alignment(first,stop),
                      phrases=[p for p in self.phrases if p["from"]<stop and p["to"]>=first],
                      words=self.words[first:stop])
        if stop<size:
            result["nextWord"] = stop
        return result

    def _pause_groups(self,a,b,fps,minimum):
        output = []
        for i,g in enumerate(self.audio.groups):
            if g.start>=b or g.end<=a or g.duration<minimum-1e-6:
                continue
            words = words_in(self.words,self.starts,g.start,g.end)
            hits = [w["i"] for w in words if spoken(caption(w)) and
                    min(g.end,bounds(w)[1])-max(g.start,bounds(w)[0])>.03]
            row = dict(id=i,start=g.start,end=g.end,duration=round(g.duration,6),
                       quietSeconds=round(g.seconds,6),briefActivitySeconds=round(g.duration-g.seconds,6),
                       recordings=list(g.regions),durationFrames=round(g.duration*fps,1),
                       context=dict(overlappingWords=hits))
            if g.duration>.040001:
                row["acousticInterior"] = dict(start=round(g.start+.02,6),end=round(g.end-.02,6))
            output.append(row)
        return output

    def review(self,project,params,fps,cancel):
        a = number(params.get("from",0.),"from")
        wanted = number(params.get("to",a+180.),"to")
        brief = flag(params,"speechReview")
        words = flag(params,"includeWords")
        waveform = flag(params,"includeWaveform")
        visuals = flag(params,"includeVisualActivity",brief)
        b = min(self.duration,wanted,a+(90 if brief else 300))
        if not 0<=a<b:
            raise SpeechError("from/to 需要有效的时间线范围。")
        units = [u for u in self.units if u["end"]>a and u["start"]<b]
        first,stop = (units[0]["from"],units[-1]["to"]+1) if units else (0,0)
        selected = self.words[first:stop]
        edge = [v for k,v in self.edges.items() if first<=k<=stop]
        check(cancel)
        takes = review_pairs(spoken_units(units,self.words))
        minimum = .25 if brief else (.04 if b-a<=30.00001 else .18)
        joins = [dict(start=t,skippedSourceSeconds=skip) for t,skip in self.audio.edits if a<=t<b]
        result = dict(analysisId=self.id,outputDuration=self.duration,language=self.detected,
                      speechInput=self.source,videoFrameRate=fps,videoFrameDuration=1/fps,
                      window=dict(start=a,end=b),units=units,defaultKeepSeconds=min(.08,2/fps),
                      pauseGroups=self._pause_groups(a,b,fps,minimum),
                      subtitleAlignment=self.alignment(first,stop),
                      fillerCandidates=[dict(i=w["i"],s=w["s"],t=w["t"]) for w in selected
                                        if spoken(w["t"]) and not spoken(caption(w))],
                      isolatedSounds=isolated_sounds(self.audio,self.words,self.starts,a,b),
                      joins=[j["start"] for j in joins] if brief else joins)
        if b<self.duration:
            result["nextStart"]=b
        if brief:
            result["takeAnchors"]=[{k:v for k,v in pair.items() if k!="occurrences"} for pair in takes]
            result["takeComparisons"]=takes
            if words:
                result["wordColumns"]=["id","start","end","raw"]
                result["wordRows"]=[[w["i"],w["s"],w["e"],w["t"]] for w in selected]
                result["edgeColumns"]=["beforeWord","evidence","suggestedAfterLeft","suggestedBeforeRight"]
                result["edgeRows"]=[[e[k] for k in result["edgeColumns"]] for e in edge]
                result["joinReview"]=joins
        else:
            result["repeatedPhrases"]=takes
            result["recordings"]=[r for r in self.audio.sources if r["start"]<b and r["end"]>a]
            result["pauses"]=[dict(id=i,start=g.start,end=g.end,maxRemoval=round(g.duration,6),
                                   durationFrames=round(g.duration*fps,1),recording=g.regions[0])
                              for i,g in enumerate(self.audio.quiet)
                              if g.duration>=minimum-1e-6 and g.start<b and g.end>a]
            if words:
                result["words"]=[dict(w,**({"before":self.edges[w["i"]]} if w["i"] in self.edges else {}),
                                      **({"after":self.edges[w["i"]+1]} if w["i"]+1 in self.edges else {}))
                                 for w in selected]
        if not brief or (words and a==0):
            result["programPauseSummary"]=self.audio.summary()
        if not brief or waveform:
            result["acoustic"]=self.audio.description(a,b,waveform)
        if visuals:
            result["screenReview"]=screen_review(project,self.audio.groups,a,b,cancel)
        return result


def from_words(snapshot,params,fps,cancel):
    requests = rows(params,"cues")
    if not requests:
        raise SpeechError("cues 不能为空。")
    words = snapshot.words
    prior = -1
    lines = []
    missing = []
    for row in requests:
        check(cancel)
        a = index(row.get("from"),len(words),"from")
        b = index(row.get("to"),len(words),"to")
        if a<=prior or a>b:
            raise SpeechError("字幕词序重叠或顺序无效。")
        missing.extend(range(prior+1,a))
        prior=b
        for key in ("text","secondary"):
            if key in row and not isinstance(row[key],str):
                raise SpeechError(f"{key} 需要文字。")
        if "text" in row and not row["text"].strip():
            raise SpeechError("text 不能为空，使用识别原文请省略此项。")
        for key in ("start","end"):
            if key in row and not 0<=number(row[key],key)<=snapshot.duration:
                raise SpeechError(f"{key} 超出当前时间线。")
        keep = flag(row,"keepInterjection")
        hold = flag(row,"holdToNext",True)
        split = snapshot.breaks[bisect_right(snapshot.breaks,a):bisect_right(snapshot.breaks,b)]
        if split and not any(spoken(caption(w)) for w in words[a:split[0]]):
            split=split[1:]
        if split and (row.get("text") or row.get("secondary")):
            ranges = ", ".join(f"{u}-{v-1}" for u,v in zip([a]+split,split+[b+1]))
            raise SpeechError(f"请按语音停顿拆分后分别填写字幕或译文。{ranges}")
        for start,stop in zip([a]+split,split+[b+1]):
            chunk=words[start:stop]
            voiced=[w for w in chunk if spoken(caption(w))]
            source=raw_text(chunk)
            text=row.get("text","".join(caption(w) for w in chunk))
            if keep and "text" not in row:
                text=source
            if not voiced and not keep and not spoken("".join(_cleanup([text]))):
                text=""
            text=_display(text,source)
            if not text:
                lines.append(None)
                continue
            x = bounds((voiced or chunk)[0])[0]
            y = bounds((voiced or chunk)[-1])[1]
            if start==a:
                x=max(x,row.get("start",x))
            explicit = stop==b+1 and "end" in row
            if explicit:
                y=row["end"]
            elif y<=x and "start" not in row:
                y=min(snapshot.duration,x+.06)
            interval(dict(start=x,end=y),snapshot.duration)
            cue = dict(id=uuid4().hex,start=x,duration=y-x,text=text,
                       second=_display(row.get("secondary",""),source))
            lines.append((cue,start,stop-1,hold and not explicit))
    missing.extend(range(prior+1,len(words)))
    visible=[line for line in lines if line]
    if not visible:
        raise SpeechError("所选词范围中没有可显示的字幕。")
    cues,gaps,review,onsets,times = [],[],[],[],[]
    for i,(cue,first,last,extend) in enumerate(visible):
        following=visible[i+1][0] if i+1<len(visible) else None
        limit=following["start"] if following else snapshot.duration
        x=cue["start"]
        y=x+cue["duration"]
        if y>limit+1e-6:
            raise SpeechError("字幕时间重叠，请检查起止时间。")
        if extend:
            n=len(lexical(cue["text"]))
            minimum=(.6 if n<=2 else .8 if n<=4 else 1. if n<=6 else 0.)
            y=min(limit,max(y,x+minimum))
            if following and limit-y<=.200001:
                y=limit
            cue["duration"]=y-x
        if following and limit-y>1e-6:
            gaps.append(dict(previousId=cue["id"],nextId=following["id"],start=y,end=limit,
                             duration=limit-y,durationFrames=(limit-y)*fps))
        if first in snapshot.slips:
            onsets.append(dict(id=cue["id"],firstWord=first,start=x,text=cue["text"],
                               recognizerEnd=words[first]["e"]))
        if len(lexical(cue["text"]))>36:
            review.append({"id":cue["id"],"from":first,"to":last,"text":cue["text"],"reason":"long_line"})
        times.append(dict(id=cue["id"],start=x,end=y,text=cue["text"]))
        cues.append(cue)
    return dict(cues=cues,count=len(cues),analysisId=snapshot.id,segmentationReview=review,
                onsetReview=onsets,omittedEmptyCues=len(lines)-len(cues),uncoveredWords=missing,
                alignment=snapshot.alignment(0,len(words)),videoFrameRate=fps,gaps=gaps,cueTimes=times)


def align_existing(project,audio,cancel):
    cues=[]
    for item in project.get("effects",[]):
        if item.get("type")!="subtitle":
            continue
        check(cancel)
        a=number(item["start"],"start")
        b=a+number(item["duration"],"duration")
        interval(dict(start=a,end=b),audio.duration)
        x,y=audio.refined(a,b,cue=True)
        cue=deepcopy(item)
        cue.update(start=x,duration=y-x)
        cue.setdefault("second","")
        cues.append(cue)
    return dict(count=len(cues),cues=cues)

