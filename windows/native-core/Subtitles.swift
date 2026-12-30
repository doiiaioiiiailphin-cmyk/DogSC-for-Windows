import Foundation
import RecorderCore

private struct CueData: Codable {
    var start: Double
    var duration: Double
    var text: String
    var second: String?
    init(_ cue: SubtitleCue) {
        start = cue.timing.startTime
        duration = cue.timing.duration
        text = cue.text
        second = cue.secondaryText ?? ""
    }

    var valid: Bool {
        // SubtitleSRT converts to integer milliseconds. Reject unrepresentable times.
        start.isFinite && duration.isFinite && abs(start) <= 4e15 && abs(duration) <= 4e15
    }

    var model: SubtitleCue {
        .init(timing:.init(startTime:start,duration:duration),text:text,secondaryText:second)
    }
}

@_cdecl("dogsc_subtitles")
public func subtitles(_ mode: Int32, _ source: UnsafePointer<UInt8>?, _ count: Int,
                      _ length: UnsafeMutablePointer<Int>?) -> UnsafeMutablePointer<UInt8>? {
    guard let source, let length, count >= 0 else { return nil }
    let input = Data(bytes:source,count:count)
    let result: Data
    switch mode {
    case 0:
        let text = String(decoding:input,as:UTF8.self)
        let values = SubtitleSRT.decode(text).map(CueData.init).filter(\.valid)
        guard let data = try? JSONEncoder().encode(values) else { return nil }
        result = data
    case 1,2:
        guard let values = try? JSONDecoder().decode([CueData].self,from:input),
              values.allSatisfy(\.valid) else { return nil }
        result = Data(SubtitleSRT.encode(values.map(\.model),secondary:mode == 2).utf8)
    case 3:
        result = Data(SubtitleText.clean(String(decoding:input,as:UTF8.self)).utf8)
    default: return nil
    }
    let buffer = UnsafeMutablePointer<UInt8>.allocate(capacity:max(1,result.count))
    length.pointee = result.count
    result.copyBytes(to:buffer,count:result.count)
    return buffer
}

@_cdecl("dogsc_free_bytes")
public func freeBytes(_ bytes: UnsafeMutablePointer<UInt8>?) { bytes?.deallocate() }
