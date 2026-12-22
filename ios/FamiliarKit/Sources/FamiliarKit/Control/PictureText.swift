// Adapted from Poki <https://github.com/JosssphZhou/poki> @ 291a904c42930b7b6a5efd3e92235ce97ca07349:
// native/ios/PokiCore/Sources/PokiCore/Computer.swift (text read from the picture: in place of the tree, or inside collapsed elements).
// Copyright (c) 2026 Joseph Zhou and contributors. Licensed under AGPL-3.0-only; see THIRD_PARTY_NOTICES.md.
// Familiar 的改动：从 Computer.read 里拆出来成纯函数，识字本身（Vision）在 ios/FamiliarControl/Automation/TextFromPicture.swift。
import CoreGraphics

/// 从截图识出来的一行字。`box` 是图的比例（0–1，原点左上），乘屏幕大小就是点。
struct PictureLine: Equatable, Sendable {
    var text: String
    var box: CGRect
}

enum PictureText {
    /// 树没读到时，识出来的字代替树：每行一个能点的 Text 元素（点它的中心），从上到下、从左到右。
    static func elements(_ lines: [PictureLine], screen: CGSize) -> [ScreenElement] {
        lines.filter { !$0.text.isEmpty }.map { element($0, screen: screen, depth: 0) }.sorted(by: readingOrder)
    }

    /// 收起的元素（`collapsed` 是它们的 node）里面识出来的字，紧跟在那个元素后面插进列表。一行字归中心落在的最后一个（最里面的）收起元素。
    static func inserted(into shown: [ScreenElement], collapsed: Set<Int>, lines: [PictureLine], screen: CGSize) -> [ScreenElement] {
        let holders = shown.filter { collapsed.contains($0.node) }
        guard !holders.isEmpty else { return shown }
        var inside: [Int: [ScreenElement]] = [:]
        for line in lines where !line.text.isEmpty {
            let frame = scaled(line.box, screen)
            guard let holder = holders.last(where: { $0.frame.contains(CGPoint(x: frame.midX, y: frame.midY)) }) else { continue }
            var e = element(line, screen: screen, depth: holder.depth + 1)
            e.node = holder.node
            e.end = holder.node
            inside[holder.node, default: []].append(e)
        }
        return shown.flatMap { e in [e] + (inside[e.node] ?? []).sorted(by: readingOrder) }
    }

    private static func element(_ line: PictureLine, screen: CGSize, depth: Int) -> ScreenElement {
        ScreenElement(type: "Text", label: line.text, value: nil, identifier: nil, frame: scaled(line.box, screen), depth: depth, fromPicture: true)
    }

    private static func scaled(_ b: CGRect, _ screen: CGSize) -> CGRect {
        CGRect(x: b.minX * screen.width, y: b.minY * screen.height, width: b.width * screen.width, height: b.height * screen.height)
    }

    private static func readingOrder(_ a: ScreenElement, _ b: ScreenElement) -> Bool {
        (a.frame.minY, a.frame.minX) < (b.frame.minY, b.frame.minX)
    }
}
