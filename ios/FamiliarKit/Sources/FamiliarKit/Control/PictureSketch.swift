// Adapted from Poki <https://github.com/JosssphZhou/poki> @ 291a904c42930b7b6a5efd3e92235ce97ca07349:
// native/ios/PokiCore/Sources/PokiCore/Picture.swift, Layout.swift (fingerprint).
// Copyright (c) 2026 Joseph Zhou and contributors. Licensed under AGPL-3.0-only; see THIRD_PARTY_NOTICES.md.
// Familiar 的改动：只保留 Apple 平台的解码路径，读不出图时退回按字节比。
import CoreGraphics
import Foundation
import ImageIO

/// 截图的粗略样子：缩成 32×64 的灰度格子，按人眼会不会觉得变了来比，而不是逐像素比。滚动条淡出、光标闪、
/// 时钟走一格只动几个格子一点点；弹出一张卡、换一页会动很多格子很多。
struct PictureSketch: Equatable {
    static let columns = 32, rows = 64
    var cells: [UInt8]
    /// 解不开图时的字节指纹：只能知道一样不一样
    var hash: UInt64?

    /// 变了的格子（灰度差超过 12/255）占多少，和把它们都框住的范围（占宽高的比例，0–1）。只有指纹时为 nil。
    struct Change: Equatable { var share: Double; var x: Double, y: Double, width: Double, height: Double }

    func change(from other: PictureSketch) -> Change? {
        guard hash == nil, other.hash == nil, cells.count == other.cells.count, !cells.isEmpty else { return nil }
        var moved = 0, left = Self.columns, right = -1, top = Self.rows, bottom = -1
        for (i, (a, b)) in zip(cells, other.cells).enumerated() where abs(Int(a) - Int(b)) > 12 {
            moved += 1
            let column = i % Self.columns, row = i / Self.columns
            left = min(left, column); right = max(right, column); top = min(top, row); bottom = max(bottom, row)
        }
        guard moved > 0 else { return Change(share: 0, x: 0, y: 0, width: 0, height: 0) }
        return Change(share: Double(moved) / Double(cells.count), x: Double(left) / Double(Self.columns), y: Double(top) / Double(Self.rows),
                      width: Double(right - left + 1) / Double(Self.columns), height: Double(bottom - top + 1) / Double(Self.rows))
    }

    /// 人会不会看出变了：超过 1% 的格子变了
    func differs(from other: PictureSketch) -> Bool {
        if let hash, let o = other.hash { return hash != o }
        guard let change = change(from: other) else { return true }
        return change.share > 0.01
    }

    init(cells: [UInt8]) {
        self.cells = cells
        hash = nil
    }

    init(image data: Data) {
        if let source = CGImageSourceCreateWithData(data as CFData, nil), let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
           let context = CGContext(data: nil, width: Self.columns, height: Self.rows, bitsPerComponent: 8, bytesPerRow: Self.columns,
                                   space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) {
            context.interpolationQuality = .medium
            context.draw(image, in: CGRect(x: 0, y: 0, width: Self.columns, height: Self.rows))
            if let pixels = context.data {
                cells = Array(UnsafeBufferPointer(start: pixels.assumingMemoryBound(to: UInt8.self), count: Self.columns * Self.rows))
                hash = nil
                return
            }
        }
        cells = []
        hash = Self.fingerprint(data)
    }

    /// FNV-1a
    static func fingerprint(_ data: Data) -> UInt64 {
        var hash: UInt64 = 0xcbf29ce484222325
        data.withUnsafeBytes { raw in
            for byte in raw.bindMemory(to: UInt8.self) { hash = (hash ^ UInt64(byte)) &* 0x100000001b3 }
        }
        return hash
    }
}
