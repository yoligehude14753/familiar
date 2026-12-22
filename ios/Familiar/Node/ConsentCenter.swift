// 告知与同意的状态和界面（文案、记录在 FamiliarKit Node/Consent.swift）：
//   连接前：没同意就盖住首次打开页和主界面，不连服务器（AppModel.foreground 不起）、不起读数据的模块（NodeSetup.start 不跑）、不往外排数据（DataSync.enqueue 丢掉）。
//   健康：第一次要读健康数据前单独问（HealthNode 调 askHealth），没同意不读、不上报。
//   设置 › 关于 ›「内容会发到哪里」（页面发 privacy.show）再看这段说明、看同意记录、改健康那一项、撤回同意。
import SwiftUI

@MainActor
final class ConsentCenter: ObservableObject {
    static let shared = ConsentCenter()
    let ledger = ConsentLedger(defaults: .standard)

    @Published private(set) var dataAgreed: Bool
    /// 选了不同意后点「再看一遍」
    @Published var reviewing = false
    @Published var showNotice = false
    @Published private(set) var askingHealth = false
    /// 记录变了：界面跟着刷新
    @Published private(set) var revision = 0
    private var healthReply: CheckedContinuation<Bool, Never>?

    private init() { dataAgreed = ledger.agreed(.data) }

    var dataDeclined: Bool { ledger.declined(.data) }
    var healthAgreed: Bool { ledger.agreed(.health) }
    var healthDeclined: Bool { ledger.declined(.health) }
    static var policyURL: URL? { ConsentCopy.policyURL(Bundle.main.object(forInfoDictionaryKey: ConsentCopy.policyKey)) }

    func decideData(_ agreed: Bool) {
        ledger.set(.data, agreed: agreed)
        dataAgreed = agreed
        reviewing = false
        revision += 1
        if agreed {
            NodeSetup.start()
            AppModel.shared.foreground()
        } else {
            AppModel.shared.background()
            HealthNode.shared.consentChanged()
        }
    }

    func withdrawData() {
        showNotice = false
        decideData(false)
    }

    /// 读健康数据前问一次；答过的直接用记录。App 不在前台问不了，回 false，由调用方说明
    func askHealth() async -> Bool {
        if let r = ledger.record(.health) { return r.agreed }
        guard NodeCmd.appActive else { return false }
        healthReply?.resume(returning: false)
        askingHealth = true
        return await withCheckedContinuation { healthReply = $0 }
    }

    func decideHealth(_ agreed: Bool) {
        ledger.set(.health, agreed: agreed)
        askingHealth = false
        revision += 1
        healthReply?.resume(returning: agreed)
        healthReply = nil
        HealthNode.shared.consentChanged()
    }
}

// MARK: - 界面

private struct ConsentParagraphs: View {
    let page: ConsentCopy.Page
    var body: some View {
        ForEach(Array(page.paragraphs.enumerated()), id: \.offset) { _, p in
            Text(p).font(.body).fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// 连接前的告知页：同意才连；不同意就停在这里，什么都不读
struct ConsentView: View {
    @ObservedObject var center: ConsentCenter
    private let lang = ConsentLang.current

    var body: some View {
        if center.dataDeclined && !center.reviewing {
            let d = ConsentCopy.declined(lang)
            VStack(spacing: 16) {
                Image(systemName: "hand.raised").font(.system(size: 40)).foregroundStyle(.secondary)
                Text(d.title).font(.title3.bold())
                Text(d.body).font(.subheadline).foregroundStyle(.secondary).multilineTextAlignment(.center)
                Button(d.again) { center.reviewing = true }.buttonStyle(.borderedProminent)
            }
            .padding(32)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color(uiColor: .systemBackground))
        } else {
            let p = ConsentCopy.data(lang)
            VStack(spacing: 0) {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        Text(p.title).font(.title.bold()).padding(.top, 32)
                        ConsentParagraphs(page: p)
                        if let u = ConsentCenter.policyURL { Link(ConsentCopy.policyLabel(lang), destination: u) }
                    }
                    .padding(24)
                }
                VStack(spacing: 10) {
                    Button { center.decideData(true) } label: { Text(p.agree).frame(maxWidth: .infinity) }
                        .buttonStyle(.borderedProminent).controlSize(.large)
                    Button { center.decideData(false) } label: { Text(p.decline).frame(maxWidth: .infinity) }
                        .buttonStyle(.bordered).controlSize(.large)
                }
                .padding(24)
            }
            .background(Color(uiColor: .systemBackground))
        }
    }
}

/// 第一次读健康数据前的那一页
struct HealthConsentView: View {
    @ObservedObject var center: ConsentCenter
    private let lang = ConsentLang.current

    var body: some View {
        let p = ConsentCopy.health(lang)
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Image(systemName: "heart.text.square").font(.system(size: 40)).foregroundStyle(.pink).padding(.top, 32)
                    Text(p.title).font(.title2.bold())
                    ConsentParagraphs(page: p)
                    if let u = ConsentCenter.policyURL { Link(ConsentCopy.policyLabel(lang), destination: u) }
                }
                .padding(24)
            }
            VStack(spacing: 10) {
                Button { center.decideHealth(true) } label: { Text(p.agree).frame(maxWidth: .infinity) }
                    .buttonStyle(.borderedProminent).controlSize(.large)
                Button { center.decideHealth(false) } label: { Text(p.decline).frame(maxWidth: .infinity) }
                    .buttonStyle(.bordered).controlSize(.large)
            }
            .padding(24)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(uiColor: .systemBackground))
    }
}

/// 设置里再看这段说明
struct PrivacyNoticeView: View {
    @ObservedObject var center: ConsentCenter
    @State private var confirming = false
    private let lang = ConsentLang.current

    var body: some View {
        let n = ConsentCopy.notice(lang)
        let health = ConsentCopy.health(lang)
        NavigationStack {
            List {
                Section {
                    ConsentParagraphs(page: ConsentCopy.data(lang))
                    Text(ConsentCopy.status(center.ledger.record(.data), lang)).font(.footnote).foregroundStyle(.secondary)
                    if let u = ConsentCenter.policyURL { Link(ConsentCopy.policyLabel(lang), destination: u) }
                }
                if HealthNode.shared.usable {
                    Section(n.healthHeader) {
                        ConsentParagraphs(page: health)
                        Text(ConsentCopy.status(center.ledger.record(.health), lang)).font(.footnote).foregroundStyle(.secondary)
                        if center.healthAgreed {
                            Button(n.withdrawHealth, role: .destructive) { center.decideHealth(false) }
                        } else {
                            Button(health.agree) { center.decideHealth(true) }
                        }
                    }
                }
                if center.dataAgreed {
                    Section {
                        Button(n.withdraw, role: .destructive) { confirming = true }
                    }
                }
            }
            .id(center.revision)
            .navigationTitle(n.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button(n.done) { center.showNotice = false } } }
            .confirmationDialog(n.withdrawConfirm, isPresented: $confirming, titleVisibility: .visible) {
                Button(n.withdraw, role: .destructive) { center.withdrawData() }
                Button(n.cancel, role: .cancel) {}
            }
        }
    }
}
