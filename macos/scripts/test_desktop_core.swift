import Foundation

// Standalone Store stub so the response logic can be tested without launching the App.
enum Store {
    static var localURL = "http://127.0.0.1:18810"
    static var roster: [RosterEntry] = []
    static var bootstrap: [String] = []
}

@main
struct DesktopCoreCheck {
    static func main() throws {
        precondition(CoreHealth(["role": "primary"]).serving)
        precondition(CoreHealth(["role": "hybrid"]).serving)
        precondition(CoreHealth(["role": "local"]).serving)
        precondition(!CoreHealth(["role": "standby"]).serving)
        precondition(!CoreHealth(["role": "primary", "draining": true]).serving)
        precondition(DesktopStatus(body: ["enabled": true, "mode": "auto", "role": "hybrid"]).prefersLocal)
        precondition(!DesktopStatus(body: ["module_enabled": false, "mode": "auto", "role": "hybrid"]).prefersLocal)
        precondition(!DesktopStatus(body: ["enabled": true, "mode": "cloud", "role": "hybrid"]).prefersLocal)

        // 独立安装时，上次成功的本机地址会和远端候选共用一份连接计划。
        let solo = RosterEntry(core_id: "mac-solo", url: Store.localURL, priority: 0)
        let remote = RosterEntry(core_id: "cloud", url: "https://cloud.example", priority: 1)
        let lan = RosterEntry(core_id: "cloud", url: "http://192.168.1.2:18810", priority: 2)
        let routes = [solo, RosterEntry(core_id: "alias", url: "http://localhost:18810/", priority: 0),
                      RosterEntry(core_id: "alias", url: "http://[::1]:18810", priority: 0),
                      RosterEntry(core_id: "mac-local", url: "http://192.168.1.3:18810", priority: 0),
                      RosterEntry(core_id: "alias", url: "http://192.168.1.4:18810", priority: 0, kind: "local"),
                      remote, lan]
        precondition(solo.recoveryTargets(role: "primary", roster: routes).isEmpty)
        precondition(solo.recoveryTargets(role: nil, roster: routes).isEmpty)
        precondition(solo.recoveryTargets(role: "local", roster: [solo]).isEmpty)
        precondition(remote.recoveryTargets(role: "standby", roster: routes).isEmpty)
        for role in ["local", "hybrid", "standby"] {
            precondition(solo.recoveryTargets(role: role, roster: routes) == [remote, lan])
        }

        let body: [String: Any] = ["error": ["code": "not_primary"], "primary": "https://cloud.example",
                                   "roster": [["core_id": "cloud", "url": "https://cloud.example", "priority": 0],
                                              ["core_id": "mac-local", "url": "http://127.0.0.1:18810", "priority": 2]]]
        precondition(CoreTopology.isNotPrimary(body))
        let topology = CoreTopology(body)
        precondition(topology.primary == "https://cloud.example")
        precondition(topology.roster.map(\.core_id) == ["cloud", "mac-local"])
        let request = try DesktopControl.request("desktop.sleep", base: "http://[::1]:18810")
        precondition(request.httpMethod == "POST" && request.url?.path == "/v1/desktop")
        do {
            _ = try DesktopControl.request("desktop.sleep", base: "https://cloud.example")
            preconditionFailure("remote control URL must be rejected")
        } catch DesktopControl.Failure.invalid { }
        do {
            _ = try DesktopControl.request("chat.stream", base: "http://127.0.0.1:18810")
            preconditionFailure("non-desktop method must be rejected")
        } catch DesktopControl.Failure.invalid { }
        print("desktop core pure checks passed")
    }
}
