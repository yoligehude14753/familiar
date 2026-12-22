// 通讯录（Contacts，docs/design/ios-node.md §2–3）：上报 ios.contacts（第一次全量，之后按指纹只传变了的、删了的发删除）；
// 命令同 Android：contacts.search / create / update / delete。备注（note）要额外的权限申请，这里不读不写。
import Contacts
import Foundation

@MainActor
final class ContactsNode: NodeCapability, NodeSource {
    static let shared = ContactsNode()

    let store = CNContactStore()
    let key = "contacts"
    let idKey = "contact_id"
    private var observer: NSObjectProtocol?

    private static let keys: [CNKeyDescriptor] = [
        CNContactFormatter.descriptorForRequiredKeys(for: .fullName),
        CNContactIdentifierKey as CNKeyDescriptor, CNContactPhoneNumbersKey as CNKeyDescriptor, CNContactEmailAddressesKey as CNKeyDescriptor,
        CNContactOrganizationNameKey as CNKeyDescriptor, CNContactJobTitleKey as CNKeyDescriptor,
    ]

    private init() {
        observer = NotificationCenter.default.addObserver(forName: .CNContactStoreDidChange, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated { DataSync.shared.sourceChanged() }
        }
    }

    var granted: Bool? {
        switch CNContactStore.authorizationStatus(for: .contacts) {
        case .notDetermined: return nil
        case .denied, .restricted: return false
        default: return true  // authorized，或 iOS 18 的「部分联系人」
        }
    }

    var permissions: [String: String] { ["contacts": granted == nil ? "not_determined" : granted! ? "granted" : "denied"] }

    var commands: [[String: Any]] {
        let fields = "name（必填，显示名，如「张三」）、phones（数组，每项 {number, type} 或直接写号码，type 默认 mobile）、emails（每项 {address, type} 或地址）、organization、job_title"
        return [
            NodeCmd.make("contacts.search", "按姓名、电话或邮箱查这台 iPhone 通讯录里的联系人（只读）。返回 contacts，每项 contact_id（改 / 删用）、name、phones[{number, type}]、emails[{address, type}]、organization、job_title。",
                         required: [("query", "string", "姓名、电话或邮箱的全部或部分")],
                         optional: [("limit", "integer", "每页最多条数，默认 20，上限 100"), ("offset", "integer", "从第几条开始，默认 0，翻页用上次的 next_offset")]),
            NodeCmd.make("contacts.create", "在 iPhone 通讯录里新建联系人。每项：\(fields)。返回 results，顺序同输入，ok=true 时带完整联系人（含 contact_id）。",
                         required: [("contacts_json", "array", "要新建的联系人数组")]),
            NodeCmd.make("contacts.update", "改 iPhone 通讯录里的联系人，每项 {contact_id, 要改的字段…}，字段同 contacts.create；给了 phones / emails 就整组替换，传空数组表示清空。",
                         required: [("updates_json", "array", "修改列表，每项 {contact_id, 要改的字段…}")]),
            NodeCmd.make("contacts.delete", "删 iPhone 通讯录里的联系人。删除前要先向用户确认是哪一个人（同名的多个要说清号码）。",
                         required: [("targets_json", "array", "要删除的联系人，每项 {contact_id}")]),
        ]
    }

    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] {
        try await need()
        switch command {
        case "contacts.search":
            guard let q = PimArgs.trimmed(params, "query") else { throw PimArgs.bad("缺少 query") }
            let limit = min(100, max(1, PimArgs.int(params, "limit") ?? 20)), offset = max(0, PimArgs.int(params, "offset") ?? 0)
            let all = try load().filter { $0.matches(q) }.sorted { $0.name < $1.name }
            let pg = PimArgs.page(all, limit: limit, offset: offset)
            return ["query": q, "count": pg.rows.count, "contacts": pg.rows.map { $0.json() }, "truncated": pg.more, "next_offset": pg.more ? offset + limit : NSNull()]
        case "contacts.create": return try await PimArgs.each(try PimArgs.items(params, "contacts_json")) { _, o in try self.create(o) }
        case "contacts.update": return try await PimArgs.each(try PimArgs.items(params, "updates_json")) { _, o in try self.update(o) }
        case "contacts.delete": return try await PimArgs.each(try PimArgs.items(params, "targets_json")) { _, o in try self.delete(o) }
        default: throw NodeError.unsupported(command)
        }
    }

    func need() async throws {
        if granted == nil, NodeCmd.appActive { await requestAccess() }
        guard granted == true else { throw NodeCmd.denied("通讯录") }
    }

    func requestAccess() async {
        _ = try? await store.requestAccess(for: .contacts)
        DataSync.shared.permissionsChanged()
    }

    // MARK: 读

    static func label(_ l: String?) -> String {
        switch l {
        case CNLabelPhoneNumberMobile: return "mobile"
        case CNLabelPhoneNumberiPhone: return "iphone"
        case CNLabelPhoneNumberMain: return "main"
        case CNLabelPhoneNumberWorkFax: return "fax_work"
        case CNLabelPhoneNumberHomeFax: return "fax_home"
        case CNLabelPhoneNumberPager: return "pager"
        case CNLabelHome: return "home"
        case CNLabelWork: return "work"
        default: return "other"
        }
    }

    static func cnLabel(_ t: String) -> String {
        switch t {
        case "mobile": return CNLabelPhoneNumberMobile
        case "iphone": return CNLabelPhoneNumberiPhone
        case "main": return CNLabelPhoneNumberMain
        case "fax_work": return CNLabelPhoneNumberWorkFax
        case "fax_home": return CNLabelPhoneNumberHomeFax
        case "pager": return CNLabelPhoneNumberPager
        case "home": return CNLabelHome
        case "work", "work_mobile": return CNLabelWork
        default: return CNLabelOther
        }
    }

    static func row(_ c: CNContact) -> ContactRow {
        let name = CNContactFormatter.string(from: c, style: .fullName) ?? c.organizationName
        return ContactRow(id: c.identifier, name: name,
                          phones: c.phoneNumbers.map { .init(value: $0.value.stringValue, type: label($0.label)) },
                          emails: c.emailAddresses.map { .init(value: $0.value as String, type: label($0.label)) },
                          organization: c.organizationName, jobTitle: c.jobTitle)
    }

    func load() throws -> [ContactRow] {
        var out: [ContactRow] = []
        try store.enumerateContacts(with: CNContactFetchRequest(keysToFetch: Self.keys)) { c, _ in out.append(Self.row(c)) }
        return out
    }

    func snapshot() async -> [String: [String: Any]]? {
        guard granted == true, let rows = try? load() else { return nil }
        var out: [String: [String: Any]] = [:]
        for r in rows where !r.name.isEmpty || !r.phones.isEmpty {
            var o = r.json()
            o.removeValue(forKey: "note")
            out[r.id] = o
        }
        return out
    }

    // MARK: 写

    private func fetch(_ id: String) throws -> CNMutableContact {
        guard let c = try? store.unifiedContact(withIdentifier: id, keysToFetch: Self.keys) else { throw ItemError("找不到 contact_id=\(id) 的联系人，可能已被删除") }
        guard let m = c.mutableCopy() as? CNMutableContact else { throw ItemError("这个联系人改不了") }
        return m
    }

    private func apply(_ o: [String: Any], to c: CNMutableContact, creating: Bool) throws {
        if creating || o["name"] != nil {
            guard let n = PimArgs.trimmed(o, "name") else { throw ItemError(creating ? "缺少 name" : "name 不能清空") }
            let parts = Self.split(n)
            c.familyName = parts.family
            c.givenName = parts.given
        }
        if let ps = try ContactInput.phones(o) { c.phoneNumbers = ps.map { CNLabeledValue(label: Self.cnLabel($0.type), value: CNPhoneNumber(stringValue: $0.value)) } }
        if let es = try ContactInput.emails(o) { c.emailAddresses = es.map { CNLabeledValue(label: Self.cnLabel($0.type), value: $0.value as NSString) } }
        if let org = o["organization"] {
            if let s = org as? String { c.organizationName = s } else if let d = org as? [String: Any] {
                c.organizationName = PimArgs.str(d, "company") ?? PimArgs.str(d, "name") ?? ""
                if let t = PimArgs.str(d, "title") { c.jobTitle = t }
            }
        }
        if o["job_title"] != nil { c.jobTitle = PimArgs.str(o, "job_title") ?? "" }
    }

    /// 中文名：第一个字作姓（复姓按常见表）；有空格的按「名 姓」/「姓 名」不猜，整串放名
    static func split(_ n: String) -> (family: String, given: String) {
        let s = n.trimmingCharacters(in: .whitespaces)
        guard !s.contains(" "), s.unicodeScalars.allSatisfy({ (0x4E00...0x9FFF).contains($0.value) }), s.count >= 2 else { return ("", s) }
        let double = ["欧阳", "司马", "上官", "诸葛", "东方", "皇甫", "尉迟", "公孙", "慕容", "长孙", "夏侯", "轩辕", "令狐", "宇文", "端木"]
        let fam = double.first { s.hasPrefix($0) && s.count > 2 } ?? String(s.prefix(1))
        return (fam, String(s.dropFirst(fam.count)))
    }

    private func create(_ o: [String: Any]) throws -> [String: Any] {
        let c = CNMutableContact()
        try apply(o, to: c, creating: true)
        let req = CNSaveRequest()
        req.add(c, toContainerWithIdentifier: nil)
        try store.execute(req)
        let saved = (try? store.unifiedContact(withIdentifier: c.identifier, keysToFetch: Self.keys)) ?? c
        return ["contact": Self.row(saved).json()]
    }

    private func update(_ o: [String: Any]) throws -> [String: Any] {
        let id = try ContactInput.id(o)
        guard ["name", "phones", "emails", "organization", "job_title"].contains(where: { o[$0] != nil }) else {
            throw ItemError("没有要改的字段（可改 name、phones、emails、organization、job_title）")
        }
        let c = try fetch(id)
        try apply(o, to: c, creating: false)
        let req = CNSaveRequest()
        req.update(c)
        try store.execute(req)
        let saved = (try? store.unifiedContact(withIdentifier: id, keysToFetch: Self.keys)) ?? c
        return ["contact": Self.row(saved).json()]
    }

    private func delete(_ o: [String: Any]) throws -> [String: Any] {
        let id = try ContactInput.id(o)
        let c = try fetch(id)
        let name = Self.row(c).name
        let req = CNSaveRequest()
        req.delete(c)
        try store.execute(req)
        return ["contact_id": id, "name": name]
    }
}
