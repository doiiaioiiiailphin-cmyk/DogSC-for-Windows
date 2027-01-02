// Immutable RecorderCore project snapshot for preview, export and hit testing.
// The input contains only relative logical media identifiers. No I/O occurs here.
import Foundation
import RecorderCore

private struct SceneSource: Decodable {
    let id: UUID
    let duration: Double
    let aspect: Double
    let cameraDuration: Double?
}

private struct SceneInput: Decodable {
    let project: RecorderProject
    let sources: [SceneSource]
    let framesPerSecond: Int
    let duration: Double
}

private enum SceneError: Error { case invalidRange, invalidBuffer, invalidSource }

private final class NativeScene {
    let document: RecorderProject
    let media: ProjectTimelineMediaPlan
    let sourceRatios: [UUID:Double]
    let aspects: RecordingAspectTransitions
    let duration: Double
    let fps: Int
    let zooms: ZoomAnimationTrack
    let spatial: ScreenMotionTrack
    let layers: LayerScene?

    init(_ input: SceneInput, _ tracks: UnsafePointer<UnsafeMutableRawPointer?>?, _ count: Int,
         _ layers: LayerScene?) throws {
        guard count == input.sources.count, input.duration > 0, input.duration.isFinite,
              input.framesPerSecond > 0 else { throw SceneError.invalidRange }
        var project=input.project
        if let layers { project.timeline.mosaicClips=layers.project.timeline.mosaicClips }
        self.layers=layers
        document=project
        duration=input.duration
        fps=input.framesPerSecond
        zooms=ZoomAnimationTrack(project.zoomAnimations,outputDuration:input.duration)
        spatial=ScreenMotionTrack(project.timeline.screenMotionClips)
        var sources=[UUID:RecordingSourceMedia]()
        var sourceAspects=[UUID:Double]()
        var crops=[UUID:NormalizedCrop]()
        var frames=[UUID:ScreenFrameStyle]()
        for (index,s) in input.sources.enumerated() {
            guard let range=MediaTimeRange(start:0,duration:s.duration),
                  s.aspect.isFinite, s.aspect>0, sources[s.id]==nil else {throw SceneError.invalidSource}
            let pointer=tracks?[index].map { Unmanaged<PointerModel>.fromOpaque($0).takeUnretainedValue() }
            let source=project.source(s.id)
            let camera=s.cameraDuration.flatMap { MediaTimeRange(start:0,duration:$0) }
            sources[s.id]=RecordingSourceMedia(manifest:source?.media,videoRange:range,
                    cameraRange:camera,pointerEvents:pointer?.track.events ?? [])
            sourceAspects[s.id]=s.aspect
            crops[s.id]=source?.crop ?? .full
            frames[s.id]=project.canvas.screenFrame
        }
        let plan=try ProjectTimelineMediaPlan(sourceSequence:project.timeline.sourceSequence,sources:sources)
        sourceRatios=sourceAspects
        media=plan
        var styles=[UUID:SegmentSceneStyle]()
        var segmentCrops=[UUID:NormalizedCrop]()
        if case let .edited(list)=project.timeline.sourceSequence {
            for segment in list {
                if let style=segment.sceneStyle { styles[segment.id]=style }
                if let crop=segment.crop { segmentCrops[segment.id]=crop }
            }
        }
        aspects=RecordingAspectTransitions(primary:plan.primary,sourceAspectRatios:sourceAspects,
                          crops:crops,frameStyles:frames,segmentStyles:styles,segmentCrops:segmentCrops)
    }

    func frame(_ time: Double,_ size: CompositionSize,_ aspect: Double,
               _ camera: CompositionSize?,_ geometry: Double?,_ layout: Double?) -> FrameScene {
        let id=media.primary.slice(atOutputTime:time)?.sourceID
        return FrameSceneEvaluator.scene(project:document,time:time,outputDuration:duration,
                    frameRate:fps,canvasSize:size,sourceAspectRatio:aspect,cameraSourceSize:camera,
                    pointerTrack:media.pointer,zoomTrack:zooms,screenMotionTrack:spatial,
                    stickerTrack:layers?.stickers,cameraTimeline:media.camera,recordingSourceID:id,
                    recordingMatches:media.recordingMatches,recordingAspects:aspects,
                    geometrySourceAspectRatio:geometry,layoutAspectRatio:layout)
    }

    func write(_ f: FrameScene, _ out: UnsafeMutablePointer<Double>, _ capacity: Int) -> Int32 {
        guard capacity>=116 else { return 0 }
        for i in 0..<116 {out[i]=0}
        func rect(_ i:Int,_ r:CompositionRect) {
            out[i]=r.x;out[i+1]=r.y;out[i+2]=r.width;out[i+3]=r.height
        }
        func point(_ i:Int,_ p:CompositionPoint) {out[i]=p.x;out[i+1]=p.y}
        let s=f.screen, q=s.projectedQuad, crop=s.sourceCrop
        rect(0,s.baseRect)
        rect(4,s.finalRect)
        point(8,q.topLeft);point(10,q.topRight);point(12,q.bottomRight);point(14,q.bottomLeft)
        out[16]=s.cornerRadius;out[17]=s.borderWidth;out[18]=s.borderOpacity;out[19]=s.opacity
        out[20]=crop.x;out[21]=crop.y;out[22]=crop.width;out[23]=crop.height
        out[24]=s.shadow?.opacity ?? 0;out[25]=s.shadow?.radius ?? 0
        out[26]=s.projectionAnchor.x;out[27]=s.projectionAnchor.y
        out[28]=s.zoomFocus.x;out[29]=s.zoomFocus.y
        out[30]=s.opening?.focus.x ?? 0.5;out[31]=s.opening?.focus.y ?? 0.5
        out[32]=s.focusBlur;out[33]=s.zoomBlur;point(34,s.motionBlur)
        out[36]=s.vignette;out[37]=s.fieldBlur;out[38]=s.focusBandAngle ?? 0
        out[39]=s.textureAmount;out[40]=s.scanlineStrength
        switch s.texture {
        case .none: break
        case .crt: out[41]=1
        case .vhs: out[41]=2
        case .fisheye: out[41]=3
        case .film: out[41]=4
        case .macro: out[41]=5
        case .prism: out[41]=6
        }
        let center=CompositionPoint(x:f.canvasSize.width*0.5,y:f.canvasSize.height*0.5)
        point(42,s.lensCenter ?? center);point(44,s.focalPoint ?? s.lensCenter ?? center)
        if case let .chrome(c)=s.decoration {
            out[46]=1
            rect(47,c.outerRect);rect(51,c.toolbarRect);rect(55,c.contentRect)
            out[59]=c.outerCornerRadius;out[60]=c.contentCornerRadius
        }
        if let a=f.camera {
            out[61]=1;rect(62,a.rect)
            out[66]=a.sourceFocus.x;out[67]=a.sourceFocus.y;out[68]=a.contentScale
            out[69]=a.cornerRadius;out[70]=a.borderWidth;out[71]=a.opacity
            out[72]=a.isMirrored ? 1 : 0;out[73]=a.shadow?.opacity ?? 0
            out[74]=a.shadow?.radius ?? 0;out[75]=a.usesCircularCorners ? 1 : 0
        }
        if let exposure=s.exposure {
            out[76]=1
            for (i,v) in [exposure.center,exposure.horizontal,exposure.vertical,exposure.xx,exposure.yy,exposure.xy].enumerated() {
                out[77+2*i]=v.x;out[78+2*i]=v.y
            }
        }
        out[89]=s.fillsFrame ? 1 : 0;rect(90,s.sourceContentRect)
        if let cursor=f.cursor {
            out[94]=1;out[95]=cursor.rotationRadians;out[96]=cursor.pressScale
            out[97]=cursor.blurRadius;out[98]=cursor.blurAngle
        }
        out[99]=f.cameraBeforeVisualOverlays ? 1 : 0
        let bounds=CGRect(x:0,y:0,width:f.canvasSize.width,height:f.canvasSize.height)
        let (origin,axis)=ScreenOpticsRenderer.axes(s,bounds)
        out[100]=origin.x;out[101]=origin.y
        out[102]=axis.x;out[103]=axis.y
        func optical(_ point:CompositionPoint?) -> CGPoint {
            guard let p=point else{return CGPoint(x:bounds.midX,y:bounds.midY)}
            return ScreenOpticsRenderer.focus(CGPoint(x:p.x,y:bounds.maxY-p.y),extent:bounds,screen:s)
        }
        let lens=optical(s.lensCenter ?? s.focalPoint)
        let plane=optical(s.focalPoint ?? s.lensCenter)
        out[104]=lens.x;out[105]=lens.y
        out[106]=plane.x;out[107]=bounds.maxY-plane.y
        out[108]=min(3,max(1,s.finalRect.width/max(1,bounds.width)))
        out[109]=s.focusBandAngle == nil ? 0 : 1
        out[110]=s.focalPoint?.x ?? lens.x
        out[111]=s.focalPoint.map { bounds.maxY-$0.y } ?? lens.y
        if let m=s.mediaTransform {
            out[112]=m.sourceAspect;out[113]=m.swapsAxes ? 1 : 0
            out[114]=m.cosine;out[115]=m.sine
        }
        if let layers {
            return layers.write(frame:f,time:f.time,output:out+116,size:capacity-116)
        }
        return 1
    }
}

@_cdecl("dogsc_scene_create")
public func sceneCreate(_ raw:UnsafePointer<UInt8>?,_ count:Int,
                        _ tracks:UnsafePointer<UnsafeMutableRawPointer?>?,_ n:Int,
                        _ layers:UnsafeMutableRawPointer?,_ reason:UnsafeMutablePointer<UInt8>?,_ bytes:Int) -> UnsafeMutableRawPointer? {
    guard let raw,count>0 else{return nil}
    do {
        let decoder=JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        let input=try decoder.decode(SceneInput.self,from:Data(bytes:raw,count:count))
        let deck=layers.map { Unmanaged<LayerScene>.fromOpaque($0).takeUnretainedValue() }
        return try Unmanaged.passRetained(NativeScene(input,tracks,n,deck)).toOpaque()
    } catch {
        if let reason,bytes>0 {
            let message=String(describing:error).utf8.prefix(bytes-1)
            for (i,b) in message.enumerated(){reason[i]=b}
            reason[message.count]=0
        }
        return nil
    }
}

@_cdecl("dogsc_scene_evaluate")
public func sceneEvaluate(_ handle:UnsafeMutableRawPointer?,_ p:UnsafePointer<Double>?,
                          _ out:UnsafeMutablePointer<Double>?,_ count:Int) -> Int32 {
    guard let handle,let p,let out,count>=116,p[1]>=1,p[2]>=1,p[3]>0,
          (0..<8).allSatisfy({p[$0].isFinite}) else {return 0}
    let scene=Unmanaged<NativeScene>.fromOpaque(handle).takeUnretainedValue()
    let camera=p[4]>0 && p[5]>0 ? CompositionSize(width:p[4],height:p[5]) : nil
    let f=scene.frame(max(0,min(scene.duration,p[0])),CompositionSize(width:p[1],height:p[2]),p[3],
                      camera,p[6]>0 ? p[6] : nil,p[7]>0 ? p[7] : nil)
    return scene.write(f,out,count)
}

@_cdecl("dogsc_scene_motion")
public func editSceneMotion(_ ptr:UnsafeMutableRawPointer?,_ mode:Int32,_ t:Double,_ scale:Double,_ end:Double,
                            _ length:UnsafeMutablePointer<Int>)->UnsafeMutablePointer<UInt8>? {
    guard let ptr,t.isFinite,scale.isFinite,end.isFinite else{return nil}
    let scene=Unmanaged<NativeScene>.fromOpaque(ptr).takeUnretainedValue()
    guard let data=editedShot(scene.document,scene.media,t,scene.duration,scale,mode,end) else{return nil}
    let output=UnsafeMutablePointer<UInt8>.allocate(capacity:max(1,data.count))
    length.pointee=data.count
    data.copyBytes(to:output,count:data.count)
    return output
}

@_cdecl("dogsc_shot_binding")
public func shotBinding(_ ptr:UnsafeMutableRawPointer?,_ raw:UnsafePointer<CChar>?,_ t:Double,
                        _ command:Int32,_ a:Double,_ b:Double,_ length:UnsafeMutablePointer<Int>)
                        ->UnsafeMutablePointer<UInt8>? {
    guard let ptr,let raw,let id=UUID(uuidString:String(cString:raw)),
          t.isFinite,a.isFinite,b.isFinite else{return nil}
    let scene=Unmanaged<NativeScene>.fromOpaque(ptr).takeUnretainedValue()
    guard let data=runShotBinding(scene.document,scene.media,scene.sourceRatios,id,t,scene.duration,command,a,b) else{return nil}
    let output=UnsafeMutablePointer<UInt8>.allocate(capacity:max(1,data.count))
    length.pointee=data.count
    data.copyBytes(to:output,count:data.count)
    return output
}

@_cdecl("dogsc_timeline_cut")
public func timelineCut(_ ptr:UnsafeMutableRawPointer?,_ raw:UnsafePointer<CChar>?,_ removing:Int32,
                        _ time:Double,_ aspect:Double,_ camera:Double,
                        _ length:UnsafeMutablePointer<Int>)->UnsafeMutablePointer<UInt8>? {
    guard let ptr,let raw else{return nil}
    let names=String(cString:raw).split(separator:",")
    let ids=Set(names.compactMap { UUID(uuidString:String($0)) })
    guard !ids.isEmpty,ids.count==names.count else{return nil}
    let scene=Unmanaged<NativeScene>.fromOpaque(ptr).takeUnretainedValue()
    guard let data=runTimelineCut(scene.document,ids,removing != 0,time,aspect,camera) else{return nil}
    let output=UnsafeMutablePointer<UInt8>.allocate(capacity:max(1,data.count))
    length.pointee=data.count
    data.copyBytes(to:output,count:data.count)
    return output
}

@_cdecl("dogsc_anchor_begin")
public func anchorBegin(_ ptr: UnsafeMutableRawPointer?, _ raw: UnsafePointer<CChar>?,
                        _ p: UnsafePointer<Double>?) -> UnsafeMutableRawPointer? {
    guard let ptr, let raw, let p, let id=UUID(uuidString:String(cString:raw)),
          (0..<6).allSatisfy({p[$0].isFinite}),p[1]>0,p[2]>0,p[3]>0 else {return nil}
    let scene=Unmanaged<NativeScene>.fromOpaque(ptr).takeUnretainedValue()
    let size=CompositionSize(width:p[1],height:p[2])
    let screen=scene.frame(p[0],size,p[3],nil,nil,nil).screen
    return beginMotionAnchor(scene.document,scene.media,scene.sourceRatios,scene.duration,p[0],p[3],id,
                             screen,CGPoint(x:p[4],y:p[5]),CGSize(width:p[1],height:p[2]))
}

@_cdecl("dogsc_canvas_preview_time")
public func canvasPreviewTime(_ ptr:UnsafeMutableRawPointer?,_ raw:UnsafePointer<CChar>?,_ time:Double)->Double {
    guard let ptr,let raw,let id=UUID(uuidString:String(cString:raw)),time.isFinite else{return time}
    let scene=Unmanaged<NativeScene>.fromOpaque(ptr).takeUnretainedValue()
    return previewTime(scene.document,id,time)
}

@_cdecl("dogsc_timeline_reveal")
public func timelineReveal(_ ptr:UnsafeMutableRawPointer?,_ raw:UnsafePointer<CChar>?,_ kind:Int32,
                           _ time:Double,_ start:Double,_ length:Double)->Double {
    guard let ptr,let raw,let id=UUID(uuidString:String(cString:raw)),
          time.isFinite,start.isFinite,length.isFinite,length>0 else{return -1}
    let scene=Unmanaged<NativeScene>.fromOpaque(ptr).takeUnretainedValue()
    return runTimelineReveal(scene.document,id,kind,time,scene.duration,start,length)
}

@_cdecl("dogsc_timeline_drag")
public func timelineDrag(_ ptr:UnsafeMutableRawPointer?,_ raw:UnsafePointer<CChar>?,_ mode:Int32,
                         _ delta:Double,_ length:UnsafeMutablePointer<Int>)->UnsafeMutablePointer<UInt8>? {
    guard let ptr,let raw,let id=UUID(uuidString:String(cString:raw)),delta.isFinite else{return nil}
    let scene=Unmanaged<NativeScene>.fromOpaque(ptr).takeUnretainedValue()
    guard let data=runTimelineDrag(scene.document,id,scene.duration,mode,delta) else{return nil}
    let output=UnsafeMutablePointer<UInt8>.allocate(capacity:max(1,data.count))
    length.pointee=data.count
    data.copyBytes(to:output,count:data.count)
    return output
}

@_cdecl("dogsc_zoom_envelope")
public func zoomEnvelope(_ ptr:UnsafeMutableRawPointer?,_ raw:UnsafePointer<CChar>?,
                         _ p:UnsafePointer<Double>?,_ count:Int,
                         _ length:UnsafeMutablePointer<Int>)->UnsafeMutablePointer<UInt8>? {
    guard let ptr,let raw,let p,count>=7,let id=UUID(uuidString:String(cString:raw)),
          (0..<7).allSatisfy({p[$0].isFinite}),p[1]>0,p[1]<65536,abs(p[4])<1000 else{return nil}
    let scene=Unmanaged<NativeScene>.fromOpaque(ptr).takeUnretainedValue()
    guard let data=envelopeData(scene.document,scene.zooms,id,p) else{return nil}
    let output=UnsafeMutablePointer<UInt8>.allocate(capacity:max(1,data.count))
    length.pointee=data.count
    data.copyBytes(to:output,count:data.count)
    return output
}

@_cdecl("dogsc_scene_screen_demo")
public func screenDemo(_ ptr:UnsafeMutableRawPointer?,_ playhead:Double,_ elapsed:Double,_ aspect:Double,
                       _ reduced:Int32,_ out:UnsafeMutablePointer<Double>?,_ count:Int)->Double {
    guard let ptr,let out,playhead.isFinite,elapsed.isFinite,aspect>0,count>=116 else{return 0}
    let scene=Unmanaged<NativeScene>.fromOpaque(ptr).takeUnretainedValue()
    let project=scene.document
    let local=project.timeline.recordingSegment(atOutputTime:playhead)?.sceneStyle
    let motion=local?.motion ?? project.motion
    let stage=ScreenStageHost(canvas:local?.canvas ?? project.canvas,motion:motion,style:motion.defaultScreenMotion)
    let (duration,frame)=stage.resolve(elapsed,aspect,reduced != 0)
    return scene.write(frame,out,count)>0 ? duration : 0
}

@_cdecl("dogsc_scene_release")
public func sceneRelease(_ ptr:UnsafeMutableRawPointer?) {
    if let ptr { Unmanaged<NativeScene>.fromOpaque(ptr).release() }
}
