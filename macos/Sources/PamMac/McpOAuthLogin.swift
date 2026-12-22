// 远程 MCP 服务（飞书、Slack、Notion …）的浏览器登录：整个授权在这台 Mac 上做，Core 只接收结果、保管令牌并负责续期。
// 为什么放在端上：Core 多半不在这台机器上，浏览器授权完跳回 127.0.0.1 时只有本机收得到；飞书这类服务又只接受回环回调。
// 做法同 sandbox-quantum/switch 桌面端的 oauth-flow.ts：本机 127.0.0.1 随机端口临时监听 /callback，拉起系统浏览器，
// 核对 state 后用授权码换令牌。发现与注册按 MCP 授权规范：401 的 WWW-Authenticate → 受保护资源元数据（RFC 9728）
// → 授权服务器元数据（RFC 8414）→ 动态注册（RFC 7591）→ PKCE（S256）。
// 页面发 {type:"mcp.oauth.login", server_url} → 回 {ok:true, login:{tokens, client, metadata, resource_metadata?}}，
// 由页面原样交 Core 的 connectors.login_save；失败回 {ok:false, reason}，reason ∈ unsupported / registration / unreachable / denied / timeout / other。
import AppKit
import CryptoKit
import Foundation
import Network

enum McpOAuthLogin {
    struct Failure: Error {
        let reason: String
    }

    static let callbackPath = "/callback"
    static let browserWaitSeconds: UInt64 = 5 * 60

    private static let activeLock = NSLock()
    nonisolated(unsafe) private static var activeCallback: LoopbackCallback?

    /// 桥入口：一次完整的浏览器登录。同一时间只留一个本机监听：再点一次登录，上一次的就作废。
    static func run(serverURL: String) async -> [String: Any] {
        guard let server = URL(string: serverURL), server.scheme?.lowercased() == "https" else {
            return ["ok": false, "reason": "unsupported"]
        }
        do {
            let login = try await perform(server: server)
            return ["ok": true, "login": login]
        } catch let failure as Failure {
            NSLog("MCP 服务登录没成：\(failure.reason)")
            return ["ok": false, "reason": failure.reason]
        } catch {
            NSLog("MCP 服务登录没成：\(error)")
            return ["ok": false, "reason": "other"]
        }
    }

    private static func perform(server: URL) async throws -> [String: Any] {
        let challenge = await probeChallenge(server)
        let resourceMetadata = await protectedResourceMetadata(server: server, advertised: challenge.resourceMetadataURL)
        let authorizationServerURL = (resourceMetadata?["authorization_servers"] as? [String])?.first.flatMap(URL.init(string:)) ?? origin(of: server)
        guard let authorizationServerURL,
              let metadata = await authorizationServerMetadata(issuer: authorizationServerURL),
              let authorizationEndpoint = (metadata["authorization_endpoint"] as? String).flatMap(URL.init(string:)),
              let tokenEndpointText = metadata["token_endpoint"] as? String,
              let tokenEndpoint = URL(string: tokenEndpointText), tokenEndpoint.scheme?.lowercased() == "https" else {
            throw Failure(reason: "unsupported")
        }

        let callback = try await LoopbackCallback.start()
        replaceActive(with: callback)
        defer { callback.stop() }
        let redirectURI = "http://127.0.0.1:\(callback.port)\(callbackPath)"

        let client = try await registerClient(metadata: metadata, authorizationServer: authorizationServerURL, redirectURI: redirectURI)
        guard let clientID = client["client_id"] as? String, !clientID.isEmpty else { throw Failure(reason: "registration") }

        let verifier = randomURLSafe(byteCount: 48)
        let state = randomURLSafe(byteCount: 32)
        let scope = challenge.scope ?? (resourceMetadata?["scopes_supported"] as? [String]).map { $0.joined(separator: " ") }
        let resource = resourceMetadata?["resource"] as? String

        var authorizationComponents = URLComponents(url: authorizationEndpoint, resolvingAgainstBaseURL: false)
        var queryItems = authorizationComponents?.queryItems ?? []
        queryItems += [
            URLQueryItem(name: "response_type", value: "code"),
            URLQueryItem(name: "client_id", value: clientID),
            URLQueryItem(name: "redirect_uri", value: redirectURI),
            URLQueryItem(name: "state", value: state),
            URLQueryItem(name: "code_challenge", value: codeChallenge(for: verifier)),
            URLQueryItem(name: "code_challenge_method", value: "S256"),
        ]
        if let scope, !scope.isEmpty {
            queryItems.append(URLQueryItem(name: "scope", value: scope))
            // OIDC：要 offline_access（续期令牌）时须带 prompt=consent，同 MCP SDK
            if scope.split(separator: " ").contains("offline_access") { queryItems.append(URLQueryItem(name: "prompt", value: "consent")) }
        }
        if let resource { queryItems.append(URLQueryItem(name: "resource", value: resource)) }
        authorizationComponents?.queryItems = queryItems
        guard let authorizationURL = authorizationComponents?.url else { throw Failure(reason: "unsupported") }

        let opened = await MainActor.run { NSWorkspace.shared.open(authorizationURL) }
        guard opened else { throw Failure(reason: "other") }

        let returned = try await callback.waitForCallback(timeoutSeconds: browserWaitSeconds)
        if returned["error"] != nil { throw Failure(reason: "denied") }
        guard let returnedState = returned["state"], returnedState == state, let code = returned["code"], !code.isEmpty else {
            throw Failure(reason: "other")
        }

        let tokens = try await exchangeCode(code: code, verifier: verifier, client: client, redirectURI: redirectURI,
                                            tokenEndpoint: tokenEndpoint, resource: resource)
        var login: [String: Any] = ["tokens": tokens, "client": client, "metadata": metadata]
        if let resourceMetadata, resourceMetadata["resource"] is String { login["resource_metadata"] = resourceMetadata }
        return login
    }

    private static func replaceActive(with callback: LoopbackCallback) {
        activeLock.lock()
        let previous = activeCallback
        activeCallback = callback
        activeLock.unlock()
        previous?.cancel()
    }

    // MARK: 发现

    /// 不带令牌请求一次 MCP 服务，从 401 的 WWW-Authenticate 里取受保护资源元数据地址和要的权限范围（飞书靠这里给 offline_access）
    private static func probeChallenge(_ server: URL) async -> (resourceMetadataURL: URL?, scope: String?) {
        var request = URLRequest(url: server)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json, text/event-stream", forHTTPHeaderField: "Accept")
        request.httpBody = Data(#"{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"Familiar","version":"1"}}}"#.utf8)
        guard let (_, response) = try? await send(request), response.statusCode == 401,
              let header = response.value(forHTTPHeaderField: "WWW-Authenticate") else { return (nil, nil) }
        return (authParameter(header, named: "resource_metadata").flatMap(URL.init(string:)), authParameter(header, named: "scope"))
    }

    /// WWW-Authenticate 里的一个参数：name="value" 或 name=value
    static func authParameter(_ header: String, named name: String) -> String? {
        let pattern = "(?:^|[\\s,])\(NSRegularExpression.escapedPattern(for: name))=(?:\"([^\"]*)\"|([^\\s,]+))"
        guard let regex = try? NSRegularExpression(pattern: pattern),
              let match = regex.firstMatch(in: header, range: NSRange(header.startIndex..., in: header)) else { return nil }
        for group in 1...2 {
            if let range = Range(match.range(at: group), in: header) { return String(header[range]) }
        }
        return nil
    }

    private static func protectedResourceMetadata(server: URL, advertised: URL?) async -> [String: Any]? {
        let candidates = [advertised, wellKnownURL(server, "oauth-protected-resource"),
                          origin(of: server).flatMap { wellKnownURL($0, "oauth-protected-resource") }].compactMap { $0 }
        for candidate in candidates {
            if let document = await getJSON(candidate), document["authorization_servers"] is [Any] { return document }
        }
        return nil
    }

    /// RFC 8414 / OIDC：路径插在 /.well-known/ 后面，再试拼在后面的老写法；有路径的授权服务器最后退回根上的元数据
    private static func authorizationServerMetadata(issuer: URL) async -> [String: Any]? {
        var candidates = [wellKnownURL(issuer, "oauth-authorization-server"), wellKnownURL(issuer, "openid-configuration")].compactMap { $0 }
        if !trimmedPath(issuer).isEmpty {
            candidates.append(issuer.appendingPathComponent(".well-known/openid-configuration"))
            if let root = origin(of: issuer), let rootMetadata = wellKnownURL(root, "oauth-authorization-server") { candidates.append(rootMetadata) }
        }
        for candidate in candidates {
            if let document = await getJSON(candidate), document["authorization_endpoint"] is String, document["token_endpoint"] is String {
                return document
            }
        }
        return nil
    }

    // MARK: 注册与换令牌

    private static func registerClient(metadata: [String: Any], authorizationServer: URL, redirectURI: String) async throws -> [String: Any] {
        let registrationEndpoint = (metadata["registration_endpoint"] as? String).flatMap(URL.init(string:))
            ?? origin(of: authorizationServer)?.appendingPathComponent("register")
        guard let registrationEndpoint else { throw Failure(reason: "registration") }
        let body: [String: Any] = [
            "redirect_uris": [redirectURI],
            "client_name": productName,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        ]
        var request = URLRequest(url: registrationEndpoint)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, response) = try await send(request)
        guard (200...201).contains(response.statusCode),
              let client = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            NSLog("MCP 服务不接受自动注册：HTTP \(response.statusCode)")
            throw Failure(reason: "registration")
        }
        return client
    }

    private static func exchangeCode(code: String, verifier: String, client: [String: Any], redirectURI: String,
                                     tokenEndpoint: URL, resource: String?) async throws -> [String: Any] {
        let clientID = client["client_id"] as? String ?? ""
        var form: [(String, String)] = [
            ("grant_type", "authorization_code"), ("code", code), ("redirect_uri", redirectURI),
            ("client_id", clientID), ("code_verifier", verifier),
        ]
        if let resource { form.append(("resource", resource)) }
        var request = URLRequest(url: tokenEndpoint)
        request.httpMethod = "POST"
        request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        let authMethod = client["token_endpoint_auth_method"] as? String ?? "none"
        if let secret = client["client_secret"] as? String, !secret.isEmpty {
            if authMethod == "client_secret_basic" {
                let credentials = "\(formEncode(clientID)):\(formEncode(secret))"
                request.setValue("Basic \(Data(credentials.utf8).base64EncodedString())", forHTTPHeaderField: "Authorization")
            } else {
                form.append(("client_secret", secret))
            }
        }
        request.httpBody = Data(form.map { "\(formEncode($0.0))=\(formEncode($0.1))" }.joined(separator: "&").utf8)
        let (data, response) = try await send(request)
        guard response.statusCode == 200,
              let tokens = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let accessToken = tokens["access_token"] as? String, !accessToken.isEmpty else {
            NSLog("MCP 服务换令牌失败：HTTP \(response.statusCode)")
            throw Failure(reason: "other")
        }
        return tokens
    }

    // MARK: 工具

    private static let session: URLSession = {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 20
        return URLSession(configuration: configuration)
    }()

    private static func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResponse = response as? HTTPURLResponse else { throw Failure(reason: "unreachable") }
            return (data, httpResponse)
        } catch let failure as Failure {
            throw failure
        } catch {
            throw Failure(reason: "unreachable")
        }
    }

    private static func getJSON(_ url: URL) async -> [String: Any]? {
        var request = URLRequest(url: url)
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        guard let (data, response) = try? await send(request), response.statusCode == 200 else { return nil }
        return try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    }

    static func origin(of url: URL) -> URL? {
        var components = URLComponents()
        components.scheme = url.scheme
        components.host = url.host
        components.port = url.port
        return components.url
    }

    private static func trimmedPath(_ url: URL) -> String {
        var path = URLComponents(url: url, resolvingAgainstBaseURL: false)?.path ?? ""
        while path.hasSuffix("/") { path.removeLast() }
        return path
    }

    /// https://host/path → https://host/.well-known/<suffix>/path（路径末尾的斜杠去掉）
    static func wellKnownURL(_ base: URL, _ suffix: String) -> URL? {
        guard var components = URLComponents(url: base, resolvingAgainstBaseURL: false) else { return nil }
        components.path = "/.well-known/\(suffix)\(trimmedPath(base))"
        components.query = nil
        components.fragment = nil
        return components.url
    }

    private static func formEncode(_ text: String) -> String {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-._~")
        return text.addingPercentEncoding(withAllowedCharacters: allowed) ?? text
    }

    static func randomURLSafe(byteCount: Int) -> String {
        var generator = SystemRandomNumberGenerator()
        let bytes = (0..<byteCount).map { _ in UInt8.random(in: .min ... .max, using: &generator) }
        return base64URL(Data(bytes))
    }

    static func codeChallenge(for verifier: String) -> String {
        base64URL(Data(SHA256.hash(data: Data(verifier.utf8))))
    }

    private static func base64URL(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }
}

/// 只听 127.0.0.1 的一次性 HTTP 监听：等浏览器跳回 /callback，把查询参数交出去，回一页「可以关掉了」。别的路径一律 404。
final class LoopbackCallback: @unchecked Sendable {
    private let listener: NWListener
    private let queue = DispatchQueue(label: "pam.mcp-oauth-callback")
    private let lock = NSLock()
    private var continuation: CheckedContinuation<[String: String], Error>?
    private var delivered: Result<[String: String], Error>?
    private(set) var port: UInt16 = 0

    private init(listener: NWListener) {
        self.listener = listener
    }

    static func start() async throws -> LoopbackCallback {
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = NWEndpoint.hostPort(host: "127.0.0.1", port: .any)
        guard let listener = try? NWListener(using: parameters) else { throw McpOAuthLogin.Failure(reason: "other") }
        let callback = LoopbackCallback(listener: listener)
        let port: UInt16 = try await withCheckedThrowingContinuation { (ready: CheckedContinuation<UInt16, Error>) in
            let resumeOnce = NSLock()
            var resumed = false
            func finish(_ result: Result<UInt16, Error>) {
                resumeOnce.lock()
                defer { resumeOnce.unlock() }
                guard !resumed else { return }
                resumed = true
                ready.resume(with: result)
            }
            listener.stateUpdateHandler = { state in
                switch state {
                case .ready: finish(.success(listener.port?.rawValue ?? 0))
                case .failed, .cancelled: finish(.failure(McpOAuthLogin.Failure(reason: "other")))
                default: break
                }
            }
            listener.newConnectionHandler = { [weak callback] connection in callback?.accept(connection) }
            listener.start(queue: callback.queue)
        }
        guard port != 0 else { throw McpOAuthLogin.Failure(reason: "other") }
        callback.port = port
        return callback
    }

    func waitForCallback(timeoutSeconds: UInt64) async throws -> [String: String] {
        let timeout = Task { [weak self] in
            try? await Task.sleep(nanoseconds: timeoutSeconds * 1_000_000_000)
            self?.deliver(.failure(McpOAuthLogin.Failure(reason: "timeout")))
        }
        defer { timeout.cancel() }
        return try await withCheckedThrowingContinuation { (waiting: CheckedContinuation<[String: String], Error>) in
            lock.lock()
            if let delivered {
                lock.unlock()
                waiting.resume(with: delivered)
                return
            }
            continuation = waiting
            lock.unlock()
        }
    }

    /// 被下一次登录顶替
    func cancel() {
        deliver(.failure(McpOAuthLogin.Failure(reason: "other")))
        stop()
    }

    func stop() {
        listener.cancel()
    }

    private func deliver(_ result: Result<[String: String], Error>) {
        lock.lock()
        guard delivered == nil else { lock.unlock(); return }
        delivered = result
        let waiting = continuation
        continuation = nil
        lock.unlock()
        waiting?.resume(with: result)
    }

    private func accept(_ connection: NWConnection) {
        connection.start(queue: queue)
        readRequestHead(connection, Data())
    }

    private func readRequestHead(_ connection: NWConnection, _ buffer: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 16384) { [weak self] data, _, isComplete, error in
            guard let self else { connection.cancel(); return }
            var buffer = buffer
            if let data { buffer.append(data) }
            if let headEnd = buffer.range(of: Data("\r\n\r\n".utf8)) {
                let requestLine = String(decoding: buffer[..<headEnd.lowerBound], as: UTF8.self).split(separator: "\r\n").first.map(String.init) ?? ""
                self.respond(to: requestLine, on: connection)
            } else if isComplete || error != nil || buffer.count >= 16384 {
                connection.cancel()
            } else {
                self.readRequestHead(connection, buffer)
            }
        }
    }

    private func respond(to requestLine: String, on connection: NWConnection) {
        let parts = requestLine.split(separator: " ")
        guard parts.count >= 2, parts[0] == "GET",
              let components = URLComponents(string: "http://127.0.0.1\(parts[1])"),
              components.path == McpOAuthLogin.callbackPath else {
            send(status: "404 Not Found", body: "", on: connection)
            return
        }
        var parameters: [String: String] = [:]
        for item in components.queryItems ?? [] { parameters[item.name] = item.value ?? "" }
        let succeeded = parameters["error"] == nil && parameters["code"] != nil
        let title = succeeded ? L("登录完成") : L("没能登录")
        let note = succeeded ? L("可以关掉这个页面，回到 Familiar 继续。") : L("这个服务没有授权成功，可以回到 Familiar 再试一次。")
        send(status: "200 OK", body: Self.page(title: title, note: note), on: connection)
        deliver(.success(parameters))
    }

    private func send(status: String, body: String, on connection: NWConnection) {
        let payload = Data(body.utf8)
        let head = "HTTP/1.1 \(status)\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: \(payload.count)\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n"
        connection.send(content: Data(head.utf8) + payload, completion: .contentProcessed { _ in connection.cancel() })
    }

    private static func page(title: String, note: String) -> String {
        func escape(_ text: String) -> String {
            text.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;").replacingOccurrences(of: ">", with: "&gt;")
        }
        return """
        <!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>\(escape(title))</title>
        <style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#fffaf2;color:#49250f;
        font:16px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}main{max-width:22rem;padding:2rem;text-align:center}
        h1{margin:0 0 .75rem;font-size:1.25rem;font-weight:600}p{margin:0;color:#76573f}</style></head>
        <body><main><h1>\(escape(title))</h1><p>\(escape(note))</p></main></body></html>
        """
    }
}
