// Compatibility surface for RecorderCore.VideoAudioAttachment on Windows.
// Use the operating system provider. Only the UUID pair is hashed.
import Foundation
import WinDigest

public enum SHA256 {
    public static func hash(data: Data) -> [UInt8] {
        var output = [UInt8](repeating: 0, count: 32)
        let status = data.withUnsafeBytes { (buffer: UnsafeRawBufferPointer) in
            dogsc_sha256(buffer.baseAddress, UInt32(buffer.count), &output)
        }
        precondition(status == 0, "BCryptHash failed")
        return output
    }
}
