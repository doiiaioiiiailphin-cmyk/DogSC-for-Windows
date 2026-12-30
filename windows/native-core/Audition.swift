// The original voices, envelopes, accents and WAV renderer are compiled
// unchanged from DogSCApp. This file supplies the external resource location,
// a Windows lock and an allocation-free boundary for the original nine cues.
import Foundation
import RecorderCore

final class OSAllocatedUnfairLock<State>: @unchecked Sendable {
    private let mutex = NSLock()
    private var state: State
    init(initialState: State) { self.state = initialState }
    func withLock<T>(_ body: (inout State) -> T) -> T {
        mutex.lock()
        defer { mutex.unlock() }
        return body(&state)
    }
}

enum InteractionFiles {
    static let location = OSAllocatedUnfairLock<URL?>(initialState: nil)
    static func open(_ path: String) -> Bool {
        let base = URL(fileURLWithPath: path, isDirectory: true)
        return location.withLock { current in
            if let current { return current == base }
            current = base
            return true
        }
    }
}

@_cdecl("dogsc_audition")
public func dogscAudition(_ name: UnsafePointer<CChar>?, _ resources: UnsafePointer<CChar>?,
                          _ target: UnsafeMutablePointer<UInt8>?, _ capacity: Int,
                          _ levels: UnsafeMutablePointer<Double>?, _ columns: Int) -> Int {
    guard let name, let resources, let target, let levels, columns >= 160,
          let id = String(validatingCString: name), let path = String(validatingCString: resources),
          !path.isEmpty, InteractionFiles.open(path) else { return 0 }
    let choice: InteractionSoundChoice
    if let m = InteractionSoundMix.Motion(rawValue: id) { choice = .motion(m) }
    else if let c = InteractionSoundMix.Click(rawValue: id) { choice = .click(c) }
    else if let k = InteractionSoundMix.Typing(rawValue: id) { choice = .typing(k) }
    else { return 0 }
    guard let result = try? InteractionAuditionSample(choice),
          result.data.count <= capacity, result.peaks.count <= columns else { return 0 }
    result.data.copyBytes(to: target, count: result.data.count)
    result.peaks.withUnsafeBufferPointer { peaks in
        if let start = peaks.baseAddress { levels.update(from: start, count: peaks.count) }
    }
    return result.data.count
}
