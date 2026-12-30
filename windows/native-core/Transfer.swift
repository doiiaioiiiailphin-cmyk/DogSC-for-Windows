import Foundation
import RecorderCore

// A path-free bridge to VisualTrackTransfer and the original primary timeline
// commands. Source URLs are logical media names only. No sample is decoded here.
private struct TransferSource: Decodable {
    let id: UUID
    let duration: Double
    let path: String
    let aspect: Double
    let audio: VideoAudioAttachment?
}

private struct TransferRequest: Decodable {
    let timeline: ProjectTimeline
    let sources: [TransferSource]
    let operation: String
    let target: UUID?
    let additional: [UUID]?
    let copyID: UUID?
    let layer: Int?
    let index: Int?
    let time: Double?
    let rate: Double?
    let transition: Double?
    let cameraMode: VideoCameraMode?
    let fileEnd: Double?
    let prepared: InsertedMedia?

    func execute() throws -> ProjectTimeline {
        // Normalize sparse v28 input for TimelineTrackLock comparisons through
        // the exact same RecorderCore Codable path as the following edit.
        if operation == "baseline" { return timeline }
        var result = timeline
        if operation == "organize" {
            result.organizeTracks()
            return result
        }
        if operation == "visual" {
            result.organizeVisualLayers()
            return result
        }
        guard let id = target else { throw VisualTrackTransferError.unsupportedClip }
        var spans: [UUID: TimeInterval] = [:]
        for entry in sources where entry.duration > 0 {
            spans[entry.id] = max(spans[entry.id] ?? 0, entry.duration)
        }
        let at = time ?? 0
        let duration = transition ?? 0.7
        switch operation {
        case "copy", "toOverlay":
            let map = try TimelineMap(sourceSequence: timeline.sourceSequence, sourceDurations: spans)
            guard let segment = map.segments.first(where: { $0.id == id }) else {
                throw VisualTrackTransferError.unsupportedClip
            }
            var info: VisualTrackTransfer.RecordingOverlayInfo?
            if segment.media == nil, let source = sources.first(where: { $0.id == segment.sourceID }) {
                info = .init(sourceID: source.id, sourcePath: source.path, fileDuration: spans[source.id] ?? source.duration,
                             aspect: source.aspect, recordingAudio: source.audio)
            }
            if operation == "copy" {
                return try VisualTrackTransfer.copyToOverlay(id, copyID: copyID ?? UUID(), in: timeline,
                    sourceDurations: spans, newVideoCameraMode: cameraMode ?? .pictureInPicture,
                    videoSourceEnd: fileEnd, recording: info)
            }
            return try VisualTrackTransfer.moveToOverlay(id, at: at, layer: layer, in: timeline, sourceDurations: spans,
                defaultTransition: duration, newVideoCameraMode: cameraMode ?? .pictureInPicture,
                videoSourceEnd: fileEnd, recording: info)
        case "toMain":
            guard let prepared else { throw VisualTrackTransferError.unsupportedClip }
            return try VisualTrackTransfer.moveToMain(id, media: prepared, at: at, in: timeline, sourceDurations: spans)
        case "overlaySpeed":
            // EditorPostProductionInspectors.setOverlayPlaybackRate(_:id:).
            guard let rate, rate > 0, let i = result.videoClips.firstIndex(where: { $0.id == id }) else {
                throw VisualTrackTransferError.unsupportedClip
            }
            try result.videoClips[i].setPlaybackRate(rate)
            let end = try TimelineMap(sourceSequence: timeline.sourceSequence, sourceDurations: spans).outputDuration
            guard end <= 0 || result.videoClips[i].timing.endTime <= end + 0.000_001 else {
                throw VideoSourceError.insufficientTimeline
            }
            result.organizeVisualLayers()
            return result
        case "primarySpeed":
            guard let rate, rate > 0 else { throw VisualTrackTransferError.unsupportedClip }
            return try ProjectTimelineEditing.settingPlaybackRate(rate, for: id, in: timeline, sourceDurations: spans)
        case "split":
            return try ProjectTimelineEditing.splitPrimarySegment(in: timeline, atOutputTime: at,
                newRightSegmentID: copyID ?? UUID(), sourceDurations: spans)
        case "trimLeft", "trimRight":
            return try ProjectTimelineEditing.trimPrimarySegment(in: timeline, segmentID: id,
                edge: operation == "trimLeft" ? .left : .right, toOutputTime: at,
                sourceDurations: spans, defaultTransitionDuration: duration)
        case "remove":
            return try ProjectTimelineEditing.removePrimarySegment(from: timeline, segmentID: id,
                sourceDurations: spans, defaultTransitionDuration: duration)
        case "move":
            return try ProjectTimelineEditing.movePrimarySegments(in: timeline, segmentIDs: Set([id] + (additional ?? [])),
                toIndex: index ?? 0, sourceDurations: spans)
        default:
            throw VisualTrackTransferError.unsupportedClip
        }
    }
}

private struct TransferResponse: Encodable {
    let timeline: ProjectTimeline?
    let error: String?
}

@_cdecl("dogsc_transfer")
public func timelineTransfer(_ source: UnsafePointer<UInt8>?, _ count: Int,
                             _ length: UnsafeMutablePointer<Int>?) -> UnsafeMutablePointer<UInt8>? {
    guard let source, let length, count > 0 else { return nil }
    length.pointee = 0
    let reply: TransferResponse
    do {
        // ProjectStore.decodeProject stores MediaAsset.importedAt in ISO 8601.
        // A timeline without an external bin would otherwise hide this mismatch.
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        let request = try decoder.decode(TransferRequest.self, from: Data(bytes: source,count: count))
        reply = TransferResponse(timeline: try request.execute(), error: nil)
    } catch VisualTrackTransferError.insufficientMainDuration {
        reply = TransferResponse(timeline: nil, error: "主轨道剩余时长不足以容纳完整叠加片段，请先延长主轨道。")
    } catch VisualTrackTransferError.unsupportedClip {
        reply = TransferResponse(timeline: nil, error: "此片段不支持在主轨道与画面叠加之间移动。")
    } catch let error as LocalizedError {
        reply = TransferResponse(timeline: nil, error: error.errorDescription ?? "此片段不支持在主轨道与画面叠加之间移动。")
    } catch {
        reply = TransferResponse(timeline: nil, error: "此片段不支持在主轨道与画面叠加之间移动。")
    }
    let encoder = JSONEncoder()
    encoder.dateEncodingStrategy = .iso8601
    guard let result = try? encoder.encode(reply) else { return nil }
    let buffer = UnsafeMutablePointer<UInt8>.allocate(capacity: max(1,result.count))
    length.pointee = result.count
    result.copyBytes(to: buffer,count: result.count)
    return buffer
}

