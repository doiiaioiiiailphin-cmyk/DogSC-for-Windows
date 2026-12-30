"""Resolve a single immutable speech snapshot to original-time edit ranges."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass

from ._evidence import (bounds, caption, check, index, interval, isolated_sounds,
                        lexical, number, raw_text, review_pairs, rows, spoken, spoken_units, words_in)
from .local import SpeechError


def merge(cuts):
    result = []
    for x,y in sorted(cuts):
        if result and x<=result[-1][1]+1e-7:
            result[-1] = (result[-1][0],max(result[-1][1],y))
        else:
            result.append((x,y))
    return result


def spans(cuts):
    return [dict(start=a,end=b) for a,b in cuts]


@dataclass
class Remaining:
    start: float
    end: float
    original: list
    brief: bool

    @property
    def duration(self):
        return self.end-self.start

    def report(self,fps):
        return dict(outputStart=round(self.start,6),frames=round(self.duration*fps),
                    originalPieces=[list(p) for p in self.original])

    def detail(self,fps):
        return dict(start=round(self.start,6),end=round(self.end,6),duration=round(self.duration,6),
                    durationFrames=round(self.duration*fps,1),containsBriefActivity=self.brief,
                    originalPieces=[list(p) for p in self.original])


def retained(snapshot,cuts):
    """Intersect kept audio with each measured quiet group on the output clock."""
    pieces = []
    previous = removed = 0.
    for a,b in cuts+[(snapshot.duration,snapshot.duration)]:
        if previous<a:
            pieces.append((previous,a,removed))
        previous,removed = b,removed+b-a
    i = 0
    result = []
    for gap in snapshot.audio.groups:
        while i<len(pieces) and pieces[i][1]<=gap.start:
            i+=1
        j=i
        while j<len(pieces) and pieces[j][0]<gap.end:
            left,right,offset=pieces[j]
            a,b=max(gap.start,left),min(gap.end,right)
            brief = gap.duration-gap.seconds>1e-6
            if b>a:
                if result and abs(result[-1].end-(a-offset))<1e-6:
                    result[-1].end=b-offset
                    result[-1].original.append((a,b))
                    result[-1].brief |= brief
                else:
                    result.append(Remaining(a-offset,b-offset,[(a,b)],brief))
            j+=1
    return result


def _tighten(snapshot,cuts,windows,explicit,fps,cancel):
    additions,details=[],[]
    margin=min(.04,1/fps)
    edges={v for p in cuts for v in p}
    for gap in retained(snapshot,cuts):
        check(cancel)
        first,last=gap.original[0][0],gap.original[-1][1]
        if not any(a<=first and b>=last for a,b in windows):
            continue
        if any(a<last and b>first for a,b in explicit):
            continue
        start=first==0 or first in edges
        end=last>=snapshot.duration-.01 or last in edges
        join=start or end or len(gap.original)>1
        if gap.duration<.25-1e-6 and not (join and gap.duration*fps>4.01):
            continue
        protected=[]
        for x,y in gap.original:
            for w in words_in(snapshot.words,snapshot.starts,x,y):
                a,b=bounds(w)
                if spoken(caption(w)) and min(y,b)-max(x,a)>.03:
                    protected.append((a,b,w["i"]))
        def trim(left,right,minimum=0.):
            available=sum(max(0.,min(right,y)-max(left,x)) for x,y in gap.original)
            if available+1e-6<minimum:
                return
            lower=left+(0. if start and left==first else margin)
            upper=right-(0. if end and right==last else margin)
            for a,b in gap.original:
                x,y=max(lower,a),min(upper,b)
                if y-x>1/120000:
                    additions.append((x,y))
                    details.append(dict(start=x,end=y,evidence="join_margin" if join else "narration_pause"))
        if protected:
            left=min(w[0] for w in protected)
            right=max(w[1] for w in protected)
            inner=left>first+.12 and right<last-.12
            trim(first,left,.60 if inner else .25)
            trim(right,last,.60 if inner else .25)
            details.append(dict(start=first,end=last,evidence="review_soft_speech" if inner else "preserve_soft_edge",
                                protectedWords=sorted({w[2] for w in protected})))
        else:
            trim(first,last)
    return merge(cuts+additions),details


def _plan(snapshot,params,fps,cancel):
    cuts = [interval(row,snapshot.duration) for row in rows(params,"ranges")]
    evidence,explicit,wide=[],[],[]
    words=snapshot.words
    for row in rows(params,"wordRanges"):
        check(cancel)
        i=index(row.get("from"),len(words),"from")
        j=index(row.get("to"),len(words),"to")
        if j<i:
            raise SpeechError("wordRanges 的终点早于起点。")
        a,b=interval(row,snapshot.duration,words[i]["s"],max(w["e"] for w in words[i:j+1]))
        cuts.append((a,b))
        timing="explicit" if "start" in row or "end" in row else "recognizer"
        evidence.append({"from":i,"to":j,"start":a,"end":b,"timing":timing,
                         "head":snapshot.edges.get(i,{}),"tail":snapshot.edges.get(j+1,{})})
    for key,role,groups in (("pauses","pause",snapshot.audio.quiet),
                            ("pauseGroups","pauseGroup",snapshot.audio.groups)):
        seen=set()
        for row in rows(params,key):
            check(cancel)
            i=index(row.get("id"),len(groups),key)
            if i in seen:
                raise SpeechError(f"{key} 的编号重复。")
            seen.add(i)
            gap=groups[i]
            keep=number(row.get("keep",min(.08,2/fps)),"keep")
            if keep<0:
                raise SpeechError("保留的停顿时长不能小于零。")
            explicit.append((gap.start,gap.end))
            if keep*fps>4.01:
                wide.append({role:i,"frames":round(keep*fps)})
            if gap.duration-keep>1/120000:
                a,b=gap.start+keep/2,gap.end-keep/2
                cuts.append((a,b))
                evidence.append({role:i,"keep":keep,"start":a,"end":b,
                                 "evidence":"low_energy" if role=="pause" else "pause_group"})
    windows=merge(interval(r,snapshot.duration) for r in rows(params,"tightenPausesIn"))
    cuts=merge(cuts)
    pacing=[]
    if windows:
        cuts,pacing=_tighten(snapshot,cuts,windows,explicit,fps,cancel)
    return cuts,evidence,pacing,wide


def _inspect(snapshot,cuts,cancel):
    words = snapshot.words
    blocked,crossing,joins=[],[],[]
    removed=set()
    removed_duration=0.
    for a,b in cuts:
        check(cancel)
        nearby=words_in(words,snapshot.starts,a,b)
        taken=[]
        clipped=[]
        clean=[edge<=1e-7 or edge>=snapshot.duration-1e-7 or snapshot.audio.near(edge) is not None
               or snapshot.audio.edit(edge-.00001,edge+.00001) is not None for edge in (a,b)]
        for w in nearby:
            x,y=bounds(w)
            if a<=(x+y)*.5<b:
                removed.add(w["i"])
                if spoken(caption(w)):
                    taken.append(w)
            for edge,safe in zip((a,b),clean):
                if not safe and w["s"]+.035<edge<w["e"]-.035 and spoken(w["t"]):
                    crossing.append(w["i"])
                    if x+.035<edge<y-.035 and spoken(caption(w)):
                        clipped.append(w)
        reason=repeat=""
        if b-a<=1.25:
            if clipped:
                reason="cut_inside_voiced_word"
            elif taken and not all(clean):
                for first,second in ((taken[0]["i"]-1,taken[0]["i"]),
                                     (taken[-1]["i"],taken[-1]["i"]+1)):
                    if not (0<=first and second<len(words)):
                        continue
                    left,right=words[first],words[second]
                    literal=lexical(left["t"])
                    if (literal and literal==lexical(right["t"]) and len(literal)<=3 and
                            right["s"]-left["e"]<.18):
                        reason,repeat="short_continuous_restart",literal
                        break
        if reason:
            blocked.append(dict(start=a,end=b,removed=raw_text(taken or clipped),repeated=repeat,reason=reason))
        joins.append(dict(start=a,end=b,outputTime=a-removed_duration,
                          removedWords=[w["i"] for w in taken],edgeInSpeech=[w["i"] for w in clipped],
                          leftLowEnergy=clean[0],rightLowEnergy=clean[1]))
        removed_duration+=b-a
    return removed,blocked,sorted(set(crossing)),joins


def _preview(snapshot,cuts,remaining,removed,crossing,fps,cancel):
    words=snapshot.words
    retained_rows,fillers,remnants=[],[],[]
    ends=[end for _,end in cuts]
    previous=-1
    buffer=[]
    def finish():
        if buffer:
            retained_rows.append({"from":buffer[0]["i"],"to":buffer[-1]["i"],"text":raw_text(buffer)})
            buffer.clear()
    for w in words:
        if w["i"]%400==0:
            check(cancel)
        if w["i"] in removed:
            finish()
            continue
        x,y=bounds(w)
        section=bisect_right(ends,(x+y)/2)
        if section!=previous:
            finish()
        previous=section
        buffer.append(w)
        if spoken(w["t"]) and not spoken(caption(w)):
            fillers.append(dict(i=w["i"],t=w["t"],s=x))
    finish()
    for (_,x),(y,_) in zip(cuts,cuts[1:]):
        if y-x<=.25:
            hits=words_in(words,snapshot.starts,x,y)
            visible=[w for w in hits if w["i"] not in removed]
            remnants.append(dict(start=x,end=y,text=raw_text(visible),wordIDs=[w["i"] for w in visible]))
    attempts=review_pairs(spoken_units(snapshot.units,words,removed))
    loose=sorted((p for p in remaining if p.duration>=.25-1e-6 or
                  len(p.original)>1 and p.duration*fps>4.01),key=lambda p:-p.duration)
    joins=[p for p in loose if len(p.original)>1]
    fragments=isolated_sounds(snapshot.audio,words,snapshot.starts,0,snapshot.duration,cuts)
    return dict(previewOnly=True,retained=retained_rows,checkWordIDs=crossing,shortRemnants=remnants,
                remainingTakeCount=len(attempts),remainingTakes=attempts[:24],
                remainingFillerCount=len(fillers),remainingFillers=fillers[:48],
                loosePauseCount=len(loose),longestRemainingPauses=[p.report(fps) for p in loose[:16]],
                looseJoinCount=len(joins),looseJoins=[p.report(fps) for p in joins[:24]],
                fragmentJoinCount=len(fragments),fragmentJoins=fragments[:16])


def resolve(snapshot,params,fps,cancel,*,preview):
    cuts,evidence,pacing,wide=_plan(snapshot,params,fps,cancel)
    removed,blocked,crossing,joins=_inspect(snapshot,cuts,cancel)
    duration=snapshot.duration-sum(b-a for a,b in cuts)
    if duration<=.00001:
        blocked.append(dict(start=0.,end=snapshot.duration,reason="empty_timeline"))
    if blocked and not preview:
        examples=", ".join(f'{p["start"]:.3f}–{p["end"]:.3f} {p["reason"]}' for p in blocked[:8])
        raise SpeechError("剪辑范围需复核，请检查 audio_preview_cuts 的 blockedCuts。"+examples)
    remaining=retained(snapshot,cuts)
    result=dict(analysisId=snapshot.id,ranges=spans(cuts),cutCount=len(cuts),
                estimatedDuration=duration,blockedCuts=blocked,boundaryEvidence=evidence+pacing)
    if "tightenPausesIn" in params:
        result["pacing"]=pacing
    if wide:
        result["widePauseRequests"]=wide
    if preview:
        result.update(_preview(snapshot,cuts,remaining,removed,crossing,fps,cancel))
    else:
        result.update(appliedRanges=spans(cuts),cutReview=joins,
                      remainingPauses=[p.detail(fps) for p in remaining if p.duration>=.25-1e-6])
    return result


def exact_ranges(params,duration):
    cuts=merge(interval(row,duration) for row in rows(params,"ranges"))
    if not cuts:
        raise SpeechError("请指定要剪掉的时间范围。")
    if duration-sum(b-a for a,b in cuts)<=.00001:
        raise SpeechError("请至少保留一个主画面片段。")
    return dict(ranges=spans(cuts),appliedRanges=spans(cuts),cutCount=len(cuts),
                estimatedDuration=duration-sum(b-a for a,b in cuts))

