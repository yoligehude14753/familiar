// 操控版自动化层的数据结构（ios/FamiliarControl/Automation/README.md）。只编进操控版 target，不含私有接口名。
import CoreGraphics
import Foundation

enum AutomationBackend: String, Sendable { case xctest, nativeServices }

struct AutomationStatus: Equatable, Sendable {
    var backend: AutomationBackend
    var state: AutomationState
    var screenLocked: Bool?
    var automationMode: Bool
    var developerImageMounted: Bool
    var osVersion: String
}

enum AutomationState: Equatable, Sendable {
    case closed
    case opening
    case waitingForPasscode
    case ready(generation: UInt64)
    case unavailable(AutomationUnavailable)

    var isReady: Bool { if case .ready = self { return true } else { return false } }
}

enum AutomationUnavailable: Equatable, Sendable {
    case unsupportedOS(String)
    case notImplemented(String)
    case developerImageMissing
    case automationRefused(code: String, detail: String)
    case passcodeDeclined
    case openFamiliarFirst
    case apiMismatch([String])
    case failed(code: String, detail: String)
}

enum Delivery: String, Sendable { case sent, notSent = "not_sent", unknown }

struct ActionOutcome: Equatable, Sendable {
    var delivery: Delivery
    var code: String?
    var detail: String?
    var ms: Int

    static func notSent(_ code: String, _ detail: String? = nil) -> ActionOutcome { ActionOutcome(delivery: .notSent, code: code, detail: detail, ms: 0) }
}

struct TouchSample: Equatable, Sendable {
    var x: Double
    var y: Double
    var t: Double
}

enum HardwareButton: String, Sendable { case home, volumeUp, volumeDown, lock }
enum AppOperation: String, Sendable { case launch, activate, terminate }

struct ReadOptions: Equatable, Sendable {
    var picture = true
    var maxDepth = 0
    var maxChildren = 0
    var textFromPicture = true
    var collapsedText = false
    /// true：树里每个有字的元素都列（不去重复文字、不去滚动条）
    var full = false
    init(picture: Bool = true, maxDepth: Int = 0, maxChildren: Int = 0, textFromPicture: Bool = true, collapsedText: Bool = false, full: Bool = false) {
        self.picture = picture; self.maxDepth = maxDepth; self.maxChildren = maxChildren
        self.textFromPicture = textFromPicture; self.collapsedText = collapsedText; self.full = full
    }
}

struct FrontApp: Equatable, Sendable {
    var bundleID: String
    var name: String
    var pid: Int32
    static let springBoard = "com.apple.springboard"
}

enum ControlSource: String, Sendable { case tree, picture, none }
enum ControlMark: String, Sendable { case same, new, moved }

struct ScreenControl: Equatable, Sendable {
    var ref: Int
    var type: String
    var label: String?
    var value: String?
    var identifier: String?
    var frame: CGRect
    var enabled: Bool
    var selected: Bool
    var focused: Bool
    var clickable: Bool
    var fromPicture: Bool
    /// 一个元素字很多、里面却什么都没列出来（App 把一整条帖子收成一个元素）
    var collapsed: Bool
    var mark: ControlMark
    var text: String { ScreenElement.join(label, value) }
}

struct ScreenChange: Equatable, Sendable {
    var elementsChanged: Bool
    var pictureChanged: Bool?
    var pictureShare: Double?
    var pictureBox: CGRect?
    var changed: Bool { elementsChanged || pictureChanged == true }
}

struct FocusedField: Equatable, Sendable {
    var value: String
    var placeholder: String?
    var frame: CGRect
}

struct ScreenReading: Sendable {
    var front: FrontApp?
    var screenSize: CGSize
    var controls: [ScreenControl] = []
    var source: ControlSource = .none
    var renumbered = false
    var change: ScreenChange?
    var screenshot: Screenshot?
    var focusedField: FocusedField?
    var locked = false
    var notes: [String] = []
    var ms = 0
}

/// 树里的一个元素，摊平后的样子（还没编号）。
struct ScreenElement: Equatable, Sendable {
    var type: String
    var label: String?
    var value: String?
    var identifier: String?
    var frame: CGRect
    var enabled = true
    var selected = false
    var focused = false
    var depth = 0
    /// 在树里按文档顺序的位置，和它里面最后一个元素的位置：node 落在 node+1...end 的都在它里面
    var node = 0
    var end = 0
    var fromPicture = false

    static func join(_ label: String?, _ value: String?) -> String {
        [label, value].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " = ")
    }
    var text: String { Self.join(label, value) }
    /// 两次读屏之间认同一个元素用
    var key: String { "\(type)|\(text)" }
    func contains(_ other: ScreenElement) -> Bool { node < other.node && other.node <= end }

    static let clickableTypes: Set<String> = [
        "Button", "Cell", "Link", "Switch", "Toggle", "TextField", "SecureTextField", "SearchField", "TextView",
        "Key", "Icon", "Tab", "MenuItem", "MenuButton", "MenuBarItem", "PopUpButton", "SegmentedControl", "Slider",
        "Stepper", "PickerWheel", "RadioButton", "CheckBox", "DisclosureTriangle", "ComboBox", "IncrementArrow",
        "DecrementArrow", "ToolbarButton", "StatusItem", "DockItem", "Text",
    ]
    var clickable: Bool { fromPicture || (enabled && Self.clickableTypes.contains(type)) }
}
