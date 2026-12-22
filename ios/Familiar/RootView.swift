// 屏幕：告知页（没同意前只有它，不连不读，ConsentCenter）→ 首次打开（扫码 / 粘贴加入链接 / 填入口地址）→ 主界面（网页）；
// 上面按需盖确认码、读健康数据前的同意、已移除、连不上、应用锁；设置里再看说明是一张表单（privacy.show）。
import SwiftUI

struct RootView: View {
    @ObservedObject var model: AppModel
    @ObservedObject var lock: AppLock
    @ObservedObject var consent = ConsentCenter.shared
    @StateObject private var page = PageState()
    @Environment(\.scenePhase) private var phase

    var body: some View {
        ZStack {
            if !consent.dataAgreed {
                ConsentView(center: consent)
            } else {
                switch model.screen {
                case .firstOpen:
                    FirstOpenView(model: model)
                case .main:
                    MainView(model: model, page: page)
                }
            }
            if let code = model.approvalCode {
                ApprovalView(model: model, code: code)
            }
            if consent.askingHealth {
                HealthConsentView(center: consent)
            }
            if lock.locked {
                AppLockOverlay(lock: lock)
            } else if phase != .active && Store.appLockEnabled {
                Color(uiColor: .systemBackground).ignoresSafeArea()  // 多任务切换器里的缩略图不露内容
            }
        }
        .sheet(isPresented: $consent.showNotice) { PrivacyNoticeView(center: consent) }
    }
}

private struct MainView: View {
    @ObservedObject var model: AppModel
    @ObservedObject var page: PageState

    var body: some View {
        ZStack {
            WebContainer(model: model, page: page).ignoresSafeArea()
            if model.removed {
                RemovedView(model: model)
            } else if page.failed || (model.pageCandidates.isEmpty && model.link != .connecting && model.link != .online) {
                OfflineView(model: model, page: page)
            } else if !page.ready {
                LoadingView(text: loadingText)
            }
        }
    }

    private var loadingText: String {
        if case .offline(let why) = model.link { return why }
        return "正在连接你的 Familiar…"
    }
}

private struct LoadingView: View {
    let text: String
    var body: some View {
        VStack(spacing: 14) {
            ProgressView()
            Text(text).font(.subheadline).foregroundStyle(.secondary).multilineTextAlignment(.center)
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(uiColor: .systemBackground))
    }
}

private struct OfflineView: View {
    @ObservedObject var model: AppModel
    @ObservedObject var page: PageState
    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "wifi.exclamationmark").font(.system(size: 40)).foregroundStyle(.secondary)
            Text("打不开 Familiar 的页面").font(.title3.bold())
            Text(model.pageCandidates.isEmpty
                 ? "现在只连得上通道，通道不能加载页面。让 iPhone 和电脑在同一个局域网，或者给电脑上的 Familiar 配一个 https 公网入口。"
                 : "确认电脑上的 Familiar 开着、iPhone 能连到它。")
                .font(.subheadline).foregroundStyle(.secondary).multilineTextAlignment(.center)
            Button("重试") { page.retry?() }
                .buttonStyle(.borderedProminent)
            Button("扫码或粘贴加入链接 / 换一个入口") { model.returnToFirstOpen() }
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(uiColor: .systemBackground))
    }
}

private struct RemovedView: View {
    @ObservedObject var model: AppModel
    @State private var busy = false
    @State private var failed = false
    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "iphone.slash").font(.system(size: 40)).foregroundStyle(.secondary)
            Text("这台 iPhone 已从设备里移除").font(.title3.bold())
            Text("要继续用，点「重新连接」；公网入口需要在已登录的设备上确认一次。").font(.subheadline).foregroundStyle(.secondary).multilineTextAlignment(.center)
            if failed { Text("没能重新连接，确认电脑上的 Familiar 开着再试。").font(.footnote).foregroundStyle(.red) }
            Button(busy ? "正在连接…" : "重新连接") {
                busy = true
                Task { failed = !(await model.rejoin()); busy = false }
            }
            .buttonStyle(.borderedProminent).disabled(busy)
            Button("扫码或粘贴加入链接 / 换一个入口") { model.returnToFirstOpen() }
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(uiColor: .systemBackground))
    }
}

private struct ApprovalView: View {
    @ObservedObject var model: AppModel
    let code: String
    var body: some View {
        VStack(spacing: 16) {
            Text("在已登录的设备上确认").font(.title3.bold())
            Text("打开电脑（或另一台已登录的设备）上的 Familiar，核对并允许这个确认码：").font(.subheadline).foregroundStyle(.secondary).multilineTextAlignment(.center)
            Text(code).font(.system(size: 40, weight: .semibold, design: .monospaced)).kerning(6).textSelection(.enabled)
            if model.approvalDeclined {
                Text("被拒绝或已过期。").font(.footnote).foregroundStyle(.red)
                Button("重新申请") { model.requestApprovalAgain() }.buttonStyle(.borderedProminent)
            } else {
                HStack(spacing: 8) { ProgressView(); Text("等待确认…").font(.footnote).foregroundStyle(.secondary) }
            }
            Button("取消") { model.cancelApproval() }
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(uiColor: .systemBackground))
    }
}

struct FirstOpenView: View {
    @ObservedObject var model: AppModel
    @State private var text = ""
    @State private var busy = false
    @State private var message: String?
    @State private var scanning = false
    @FocusState private var focused: Bool
    static let downloadURL = URL(string: "https://familiar.yoliyoli.uk/download")!

    private var join: FirstOpen.Join? { FirstOpen.parseJoin(text) }
    private var entry: FirstOpen.Entry? { join == nil ? FirstOpen.parseEntry(text) : nil }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                if model.hasCore {
                    Button("返回") { model.backToMain() }.disabled(busy)
                }
                Text("连接你的 Familiar").font(.largeTitle.bold()).padding(.top, model.hasCore ? 0 : 40)
                Text("iPhone 上的 Familiar 是你电脑上 Familiar 的窗口：对话、记忆和模型都在你自己的电脑上。先在电脑上装好 Familiar，再在它的「设备」页点「添加手机」，用这里扫码。")
                    .font(.body).foregroundStyle(.secondary)

                Button { scanning = true } label: {
                    Label("扫码加入", systemImage: "qrcode.viewfinder").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent).controlSize(.large).disabled(busy)

                Button { paste() } label: {
                    Label("粘贴加入链接", systemImage: "doc.on.clipboard").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered).controlSize(.large).disabled(busy)

                VStack(alignment: .leading, spacing: 8) {
                    Text("或者填入口地址").font(.headline)
                    TextField("http://192.168.1.8:18810", text: $text)
                        .textFieldStyle(.roundedBorder)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                        .submitLabel(.go)
                        .focused($focused)
                        .onSubmit(submit)
                        .onChange(of: text) { message = nil }
                    Text("和电脑在同一个局域网时可以直接填它的地址；公网入口要在已登录的设备上确认一次。")
                        .font(.footnote).foregroundStyle(.secondary)
                    Button(busy ? "正在连接…" : "连接", action: submit)
                        .buttonStyle(.bordered)
                        .disabled(busy || (join == nil && entry == nil))
                }
                .padding(.top, 8)

                if let message {
                    Text(message).font(.footnote).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true)
                }

                Divider().padding(.top, 12)
                VStack(alignment: .leading, spacing: 6) {
                    Text("还没有 Familiar？先在电脑上装").font(.subheadline)
                    Link("familiar.yoliyoli.uk/download", destination: Self.downloadURL).font(.subheadline)
                }
            }
            .padding(24)
        }
        .scrollDismissesKeyboard(.interactively)
        .onAppear(perform: takePending)
        .onChange(of: model.pendingLink) { takePending() }
        .sheet(isPresented: $scanning) {
            QRScannerSheet { code in
                text = code
                submit()
            }
        }
    }

    private func takePending() {
        guard let s = model.pendingLink else { return }
        model.pendingLink = nil
        text = s
        submit()
    }

    private func paste() {
        guard let s = UIPasteboard.general.string?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty else {
            message = "剪贴板里没有内容。在电脑上点「复制链接」，发到 iPhone 上再粘贴。"
            return
        }
        text = s
        if FirstOpen.parseJoin(s) != nil { submit() } else if FirstOpen.parseEntry(s) == nil { message = "剪贴板里不是加入链接或入口地址。" }
    }

    private func submit() {
        guard !busy else { return }
        focused = false
        let j = join, e = entry
        guard j != nil || e != nil else { message = "认不出这个链接或地址。"; return }
        busy = true
        message = nil
        Task {
            let err: String?
            if let j { err = await model.join(j) } else { err = await model.connectEntry(e!) }
            busy = false
            message = err
            if err == nil { text = "" }
        }
    }
}
