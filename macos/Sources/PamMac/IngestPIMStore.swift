// 日历 / 提醒 / 通讯录的系统读取（EventKit、Contacts）：给 IngestPIM 的三个 PIMSnapshotSource 提供快照，并把系统变更通知转成增量触发。
// 授权：首次由摄取启动时向系统要一次（Info.plist 有用途说明），拒绝后不再弹，源记 permission_missing，用户可在系统设置里补开。
import Contacts
import EventKit
import Foundation

final class IngestPIMStore {
    let events = EKEventStore()
    let contacts = CNContactStore()
    private var observers: [NSObjectProtocol] = []

    static func calendarGranted() -> Bool { EKEventStore.authorizationStatus(for: .event) == .fullAccess }
    static func remindersGranted() -> Bool { EKEventStore.authorizationStatus(for: .reminder) == .fullAccess }
    static func contactsGranted() -> Bool { CNContactStore.authorizationStatus(for: .contacts) == .authorized }

    /// granted / denied / not_determined，给 ingest.status 用
    static func states() -> [String: String] {
        func ek(_ s: EKAuthorizationStatus) -> String {
            switch s {
            case .fullAccess: return "granted"
            case .notDetermined: return "not_determined"
            case .writeOnly, .denied, .restricted: return "denied"
            @unknown default: return "denied"
            }
        }
        let c = CNContactStore.authorizationStatus(for: .contacts)
        return ["calendar": ek(EKEventStore.authorizationStatus(for: .event)), "reminders": ek(EKEventStore.authorizationStatus(for: .reminder)),
                "contacts": c == .authorized ? "granted" : c == .notDetermined ? "not_determined" : "denied"]
    }

    /// 没决定过的才问（系统只弹一次）；已拒绝的不再打扰
    func requestIfNeeded() async {
        if EKEventStore.authorizationStatus(for: .event) == .notDetermined { _ = try? await events.requestFullAccessToEvents() }
        if EKEventStore.authorizationStatus(for: .reminder) == .notDetermined { _ = try? await events.requestFullAccessToReminders() }
        if CNContactStore.authorizationStatus(for: .contacts) == .notDetermined { _ = try? await contacts.requestAccess(for: .contacts) }
    }

    /// 变更通知：日历和提醒共用 EKEventStoreChanged，通讯录 CNContactStoreDidChange
    func observe(_ onChange: @escaping (String) -> Void) {
        let nc = NotificationCenter.default
        observers.append(nc.addObserver(forName: .EKEventStoreChanged, object: events, queue: nil) { _ in
            onChange("calendar"); onChange("reminders")
        })
        observers.append(nc.addObserver(forName: .CNContactStoreDidChange, object: nil, queue: nil) { _ in onChange("contacts") })
    }

    deinit { observers.forEach(NotificationCenter.default.removeObserver) }

    func sources() -> [SyncSource] {
        [
            PIMSnapshotSource(name: "calendar", removedKind: "calendar.event.removed",
                              available: { true }, snapshot: { [weak self] now in try self?.calendarSnapshot(now) ?? [] },
                              older: { [weak self] from, to in try self?.calendarItems(from, to) ?? [] }),
            PIMSnapshotSource(name: "reminders", removedKind: "reminder.removed",
                              available: { true }, snapshot: { [weak self] now in try self?.reminderSnapshot(now) ?? [] }),
            PIMSnapshotSource(name: "contacts", removedKind: "contact.removed",
                              available: { true }, snapshot: { [weak self] now in try self?.contactSnapshot(now) ?? [] }),
        ]
    }

    func calendarSnapshot(_ now: Date) throws -> [SnapshotItem] {
        guard Self.calendarGranted() else { throw IngestError.permission("calendar") }
        let w = PIMSnapshotSource.calendarWindow
        return try calendarItems(now.addingTimeInterval(-w.before), now.addingTimeInterval(w.after))
    }

    /// [from, to) 里的日程实例（EventKit 一次最多查 4 年，history 模式按一年一段来要）
    func calendarItems(_ from: Date, _ to: Date) throws -> [SnapshotItem] {
        guard Self.calendarGranted() else { throw IngestError.permission("calendar") }
        let pred = events.predicateForEvents(withStart: from, end: to, calendars: nil)
        return events.events(matching: pred).map { e in
            // 重复日程每次发生是同一个 eventIdentifier：加上这次的开始时间区分
            let occ = e.hasRecurrenceRules ? "@" + Ingest.fmt(e.occurrenceDate?.timeIntervalSince1970 ?? e.startDate.timeIntervalSince1970) : ""
            let attendees = (e.attendees ?? []).compactMap { a -> String? in
                let n = a.name ?? ""
                let mail = a.url.scheme == "mailto" ? String(a.url.absoluteString.dropFirst(7)) : ""
                return n.isEmpty ? (mail.isEmpty ? nil : mail) : (mail.isEmpty ? n : "\(n) <\(mail)>")
            }
            return PIMSnapshotSource.item(PIMEvent(
                id: (e.calendarItemIdentifier) + occ, title: e.title ?? "", start: e.startDate, end: e.endDate, allDay: e.isAllDay,
                location: e.location ?? "", notes: e.notes ?? "", calendar: e.calendar?.title ?? "", attendees: attendees,
                organizer: e.organizer?.name ?? "", url: e.url?.absoluteString ?? ""))
        }
    }

    func reminderSnapshot(_ now: Date) throws -> [SnapshotItem] {
        guard Self.remindersGranted() else { throw IngestError.permission("reminders") }
        let pred = events.predicateForReminders(in: nil)
        let sem = DispatchSemaphore(value: 0)
        var got: [EKReminder] = []
        events.fetchReminders(matching: pred) { r in got = r ?? []; sem.signal() }
        guard sem.wait(timeout: .now() + 30) == .success else { throw IngestError.failed("reminders_timeout") }
        return got.map { r in
            PIMSnapshotSource.item(PIMReminder(
                id: r.calendarItemIdentifier, title: r.title ?? "", list: r.calendar?.title ?? "",
                due: r.dueDateComponents.flatMap { Calendar.current.date(from: $0) }, completed: r.isCompleted,
                completedAt: r.completionDate, notes: r.notes ?? "", priority: r.priority, modifiedAt: r.lastModifiedDate), now: now)
        }
    }

    func contactSnapshot(_ now: Date) throws -> [SnapshotItem] {
        guard Self.contactsGranted() else { throw IngestError.permission("contacts") }
        let keys: [CNKeyDescriptor] = [
            CNContactFormatter.descriptorForRequiredKeys(for: .fullName),
            CNContactOrganizationNameKey as CNKeyDescriptor, CNContactJobTitleKey as CNKeyDescriptor,
            CNContactEmailAddressesKey as CNKeyDescriptor, CNContactPhoneNumbersKey as CNKeyDescriptor,
            CNContactBirthdayKey as CNKeyDescriptor, CNContactPostalAddressesKey as CNKeyDescriptor,
        ]
        var out: [SnapshotItem] = []
        let req = CNContactFetchRequest(keysToFetch: keys)
        let addr = CNPostalAddressFormatter()
        try contacts.enumerateContacts(with: req) { c, _ in
            let bd = c.birthday.map { b in [b.year, b.month, b.day].compactMap { $0 }.filter { $0 != NSDateComponentUndefined }.map(String.init).joined(separator: "-") } ?? ""
            out.append(PIMSnapshotSource.item(PIMContact(
                id: c.identifier, name: CNContactFormatter.string(from: c, style: .fullName) ?? "",
                organization: c.organizationName, jobTitle: c.jobTitle,
                emails: c.emailAddresses.map { $0.value as String }, phones: c.phoneNumbers.map { $0.value.stringValue },
                birthday: bd, addresses: c.postalAddresses.map { addr.string(from: $0.value).replacingOccurrences(of: "\n", with: ", ") }), now: now))
        }
        return out
    }
}
