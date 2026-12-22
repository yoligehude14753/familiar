// 小组件扩展：锁屏 / 主屏幕「问 Familiar」小组件、控制中心按钮（iOS 18 起，也能放到操作按钮上）、审批的实时活动（锁屏和灵动岛上只提醒，点开 Familiar 在卡上批）。
// 都不读数据、不联网：小组件和控制只是打开 Familiar；实时活动的内容由 Core 推送带来，实时活动不带决定按钮（Shared/ApprovalActivity.swift）。
import ActivityKit
import AppIntents
import SwiftUI
import WidgetKit

@main
struct FamiliarWidgets: WidgetBundle {
    var body: some Widget {
        AskWidget()
        ApprovalLiveActivity()
        if #available(iOS 18.0, *) {
            AskControl()
        }
    }
}

// MARK: - 问 Familiar 小组件

struct AskEntry: TimelineEntry { let date: Date }

struct AskProvider: TimelineProvider {
    func placeholder(in context: Context) -> AskEntry { AskEntry(date: .now) }
    func getSnapshot(in context: Context, completion: @escaping (AskEntry) -> Void) { completion(AskEntry(date: .now)) }
    func getTimeline(in context: Context, completion: @escaping (Timeline<AskEntry>) -> Void) {
        completion(Timeline(entries: [AskEntry(date: .now)], policy: .never))
    }
}

struct AskWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "dev.yoli.pam.ios.widget.ask", provider: AskProvider()) { _ in AskView() }
            .configurationDisplayName("问 Familiar")
            .description("在锁屏或主屏幕上点一下就打开 Familiar。")
            .supportedFamilies([.accessoryCircular, .accessoryRectangular, .accessoryInline, .systemSmall])
    }
}

struct AskView: View {
    @Environment(\.widgetFamily) private var family

    var body: some View {
        content
            .containerBackground(.fill.tertiary, for: .widget)
            .widgetURL(URL(string: "familiar://open"))
    }

    @ViewBuilder private var content: some View {
        switch family {
        case .accessoryCircular:
            ZStack {
                AccessoryWidgetBackground()
                Image(systemName: "bubble.left.fill").font(.title3)
            }
        case .accessoryInline:
            Label("问 Familiar", systemImage: "bubble.left")
        case .accessoryRectangular:
            VStack(alignment: .leading, spacing: 2) {
                Label("Familiar", systemImage: "bubble.left.fill").font(.headline)
                Text("点一下和我说话").font(.caption)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        default:
            VStack(alignment: .leading, spacing: 6) {
                Image(systemName: "bubble.left.fill").font(.title)
                Spacer(minLength: 0)
                Text("问 Familiar").font(.headline)
                Text("点一下和我说话").font(.caption).foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }
}

// MARK: - 控制中心 / 操作按钮

@available(iOS 18.0, *)
struct AskControl: ControlWidget {
    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: "dev.yoli.pam.ios.control.ask") {
            ControlWidgetButton(action: OpenFamiliarIntent()) {
                Label("问 Familiar", systemImage: "bubble.left")
            }
        }
        .displayName("问 Familiar")
        .description("打开 Familiar 和我说话。")
    }
}

// MARK: - 审批实时活动

struct ApprovalLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: ApprovalAttributes.self) { ctx in
            ApprovalCard(id: ctx.attributes.approvalId, state: ctx.state)
                .padding(16)
        } dynamicIsland: { ctx in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Image(systemName: "checkmark.shield").font(.title2)
                }
                DynamicIslandExpandedRegion(.center) {
                    Text(ctx.state.title).font(.headline).lineLimit(1)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(ctx.state.body).font(.subheadline).lineLimit(2)
                        ApprovalButtons(id: ctx.attributes.approvalId, status: ctx.state.status)
                    }
                }
            } compactLeading: {
                Image(systemName: "checkmark.shield")
            } compactTrailing: {
                Text(ApprovalCard.statusText(ctx.state.status)).font(.caption2)
            } minimal: {
                Image(systemName: "checkmark.shield")
            }
        }
    }
}

struct ApprovalCard: View {
    let id: String
    let state: ApprovalAttributes.ContentState

    static func statusText(_ s: String) -> String {
        switch s {
        case "approved": return "已允许"
        case "denied": return "已拒绝"
        case "failed": return "没处理成"
        default: return "等你确认"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label(state.title, systemImage: "checkmark.shield").font(.headline).lineLimit(1)
                Spacer()
                Text(Self.statusText(state.status)).font(.caption).foregroundStyle(.secondary)
            }
            Text(state.body).font(.subheadline).lineLimit(3)
            ApprovalButtons(id: id, status: state.status)
        }
    }
}

struct ApprovalButtons: View {
    let id: String
    let status: String

    var body: some View {
        if status == "pending" || status == "failed" {
            Text("点开 Familiar 在卡上处理").font(.caption).foregroundStyle(.secondary)
        }
    }
}
