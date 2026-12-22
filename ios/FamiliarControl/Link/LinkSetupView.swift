// 引导页：现在差哪一步、去哪里点；能直接跳设置的给按钮。文案都在 LinkCopy（第一人称、中英文）。
import SwiftUI
import UniformTypeIdentifiers
import UIKit

struct LinkSetupView: View {
    @ObservedObject var hub: LinkHub = .shared
    @State private var picking = false
    @State private var pickFailed = false
    private let lang = LinkLang.current

    /// 清单里列的步骤（unsupported / ready 不单列；信任开发者在打开 App 之前就做完了，不列）
    private static let listed: [LinkStep] = [.developerMode, .pairing, .loopback, .diskImage, .uiAutomation, .passcode]

    var body: some View {
        let r = hub.readiness
        List {
            Section {
                VStack(alignment: .leading, spacing: 10) {
                    Text(LinkCopy.title(r.step, lang: lang)).font(.headline)
                    Text(r.say).font(.body)
                    if let place = r.whereToGo {
                        Label(place, systemImage: "gearshape").font(.callout).foregroundStyle(.secondary)
                    }
                    if r.step == .diskImage, let p = hub.downloadProgress {
                        ProgressView(value: p)
                    } else if r.selfHealing && !r.ready {
                        ProgressView()
                    }
                    action(r)
                }
                .padding(.vertical, 6)
            }
            Section {
                ForEach(Self.listed, id: \.self) { step in
                    HStack {
                        Image(systemName: icon(step, current: r.step))
                            .foregroundStyle(step == r.step ? Color.accentColor : .secondary)
                        Text(LinkCopy.title(step, lang: lang))
                            .foregroundStyle(step == r.step ? .primary : .secondary)
                    }
                }
            }
            Section {
                Text(LinkCopy.everyRestart(lang)).font(.footnote).foregroundStyle(.secondary)
                if r.passcodeNeededOnFirstUse {
                    Text(LinkCopy.firstUseHint(lang)).font(.footnote).foregroundStyle(.secondary)
                }
            }
        }
        .navigationTitle(lang == .zh ? "接上这台 iPhone" : "Connect this iPhone")
        .fileImporter(isPresented: $picking, allowedContentTypes: [UTType(filenameExtension: "mobiledevicepairing") ?? .data, .propertyList, .data]) { result in
            if case .success(let url) = result { pickFailed = !hub.importPairing(from: url) }
        }
        .alert(lang == .zh ? "这不是配对文件" : "That isn't a pairing file", isPresented: $pickFailed) {
            Button(lang == .zh ? "好" : "OK", role: .cancel) {}
        }
        .onAppear { hub.foreground() }
    }

    @ViewBuilder private func action(_ r: LinkReadiness) -> some View {
        switch (r.step, r.reason) {
        case (.pairing, _):
            Button(lang == .zh ? "选择配对文件" : "Choose Pairing File") { picking = true }.buttonStyle(.borderedProminent)
        case (.loopback, "connecting"):
            EmptyView()
        case (.loopback, "unavailable"):
            EmptyView()
        case (.loopback, _):
            Button(lang == .zh ? "打开本机连接" : "Turn On Local Connection") { Task { await hub.connectTunnel() } }.buttonStyle(.borderedProminent)
        case (.diskImage, "download_failed"), (.diskImage, "network"), (.diskImage, "refused"):
            Button(lang == .zh ? "重试" : "Try Again") { hub.retry() }.buttonStyle(.borderedProminent)
        case (.developerMode, _), (.uiAutomation, _), (.trustDeveloper, _), (.unsupported, _):
            Button(lang == .zh ? "去设置" : "Open Settings") { Self.openSettings(r.settingsURL) }.buttonStyle(.borderedProminent)
        default:
            EmptyView()
        }
    }

    private func icon(_ step: LinkStep, current: LinkStep) -> String {
        if current == .ready { return "checkmark.circle.fill" }
        guard let i = Self.listed.firstIndex(of: step), let c = Self.listed.firstIndex(of: current) else { return "circle" }
        return i < c ? "checkmark.circle.fill" : (i == c ? "arrow.right.circle.fill" : "circle")
    }

    /// 能直接跳的设置页；打不开就打开「设置」里本 App 的页
    static func openSettings(_ link: String?) {
        let fallback = URL(string: UIApplication.openSettingsURLString)!
        guard let link, let url = URL(string: link) else { UIApplication.shared.open(fallback); return }
        UIApplication.shared.open(url) { opened in if !opened { UIApplication.shared.open(fallback) } }
    }
}
