// 健康（同 Android HealthCommands + HealthWatcher）：health.read 读「健康」App（HealthKit）里的步数、距离、消耗、心率、静息心率、睡眠、锻炼、体重、血氧；
// 主动上报 health 源：今天步数和最近心率，HealthKit 后台推送（HKObserverQuery + enableBackgroundDelivery，每小时最多一次）叫醒时读一次，有变化才报。
// 只读不写。第一次调 health.read 时（在前台）先问用户同不同意把健康数据发给他配置的模型服务（ConsentCenter），同意了才请 HealthKit 授权；
// 没同意不读、不上报。HealthKit 不告诉 App 读权限给没给，结果带 permission_note（FamiliarKit HealthArgs）。
// 工程里没有用途说明 NSHealthShareUsageDescription 时（ios-release 还没加）一律回 unavailable，不去碰 HealthKit（碰了会崩）。
import HealthKit
import UIKit

@MainActor
final class HealthNode: NodeCapability {
    static let shared = HealthNode()
    private let store = HKHealthStore()
    private let d = UserDefaults.standard
    private var observing = false
    private var queries: [HKObserverQuery] = []

    var usable: Bool { HKHealthStore.isHealthDataAvailable() && Bundle.main.object(forInfoDictionaryKey: "NSHealthShareUsageDescription") != nil }
    /// 问过授权（用户看过授权页）；HealthKit 不说给没给
    var asked: Bool { d.bool(forKey: "node.health.asked") }

    var commands: [[String: Any]] {
        guard usable else { return [] }
        return [NodeCmd.make("health.read",
            "读 iPhone「健康」App 里的健康数据（Apple Watch、手环、运动 App 写进去的）。metrics 必填，数组或逗号分隔字符串，取值：steps（步数）、distance（步行跑步距离，米）、"
            + "active_calories（活动消耗，千卡）、total_calories（总消耗，千卡）、heart_rate（心率）、resting_heart_rate（静息心率）、sleep（睡眠）、exercise（锻炼记录）、weight（体重，千克）、oxygen_saturation（血氧，%）。"
            + "start_date / end_date 可选，ISO 日期或时间，默认今天 0 点到现在；只给日期的 end_date 包含当天整天；汇总时最长 \(HealthArgs.maxDays) 天。"
            + "aggregate 默认 true：steps / distance / 卡路里返回 total 和 days[{date, value}]；heart_rate / resting_heart_rate / oxygen_saturation 返回 min、avg、max 和 latest；weight 返回截止 end_date 的最近一次 latest{time, kg}。"
            + "aggregate=false 返回明细 records（心率是 samples），每条带 source（写入数据的 App），最多 limit 条，truncated=true 表示还有更多。"
            + "sleep 和 exercise 总是列 sessions（睡眠带 stage_minutes：deep / light / rem / awake / in_bed 等；锻炼带 type、duration_minutes）。"
            + "返回 results 数组（每项一个指标，带 metric、unit），读失败的在 errors。iPhone 不告诉 App 读权限给没给：某项为空可能是没有记录，也可能是用户没允许，照 permission_note 如实说，不要编造。"
            + "第一次读时 Familiar 要在前台：Familiar 先问用户同不同意把健康数据发给模型服务，同意了 iPhone 再弹健康授权页；用户没同意回 permission_denied，照实告诉他、不要再催。",
            required: [("metrics", "array", "要读的指标：数组或逗号分隔，如 [\"steps\",\"sleep\"] 或 \"steps,heart_rate\"")],
            optional: [("start_date", "string", "开始，ISO 日期或时间，默认今天 0 点"), ("end_date", "string", "结束，ISO 日期或时间，默认现在；只给日期时包含当天"),
                       ("aggregate", "boolean", "是否汇总，默认 true；false 返回明细"),
                       ("limit", "integer", "aggregate=false 时每个指标最多返回多少条，默认 \(HealthArgs.defaultLimit)，上限 \(HealthArgs.maxLimit)")],
            timeout: 60_000)]
    }

    var permissions: [String: String] {
        guard usable else { return [:] }
        let c = ConsentCenter.shared
        return ["health": c.healthDeclined ? "denied" : (c.healthAgreed && asked) ? "granted" : "not_determined"]
    }

    func setup() { if usable && asked && consented { observe() } }

    private var consented: Bool { ConsentCenter.shared.dataAgreed && ConsentCenter.shared.healthAgreed }

    /// 同意 / 撤回（告知页、设置里）之后：撤回就停掉后台推送，同意且授权过就开
    func consentChanged() {
        NodeHost.shared.changed()
        guard usable else { return }
        if consented {
            if asked { observe() }
        } else if observing {
            for q in queries { store.stop(q) }
            queries = []
            observing = false
            store.disableAllBackgroundDelivery { _, _ in }
        }
    }

    /// 读之前：没问过就（在前台）先问同不同意；没同意如实告诉 Core
    private func consent() async throws {
        let c = ConsentCenter.shared
        if c.healthDeclined { throw NodeError(code: "permission_denied", message: ConsentCopy.healthDeclinedForCore) }
        if c.healthAgreed { return }
        guard NodeCmd.appActive else {
            throw NodeError(code: "permission_denied", message: "还没问过用户同不同意把健康数据发给模型服务：请他打开 Familiar 再问一次，Familiar 会先问他。")
        }
        guard await c.askHealth() else { throw NodeError(code: "permission_denied", message: ConsentCopy.healthDeclinedForCore) }
    }

    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] {
        guard command == "health.read" else { throw NodeError.unsupported(command) }
        return try await read(params)
    }

    // MARK: - 授权

    private static let reportTypes: [HKQuantityType] = [HKQuantityType(.stepCount), HKQuantityType(.heartRate)]

    private func types(_ metrics: [String]) -> Set<HKObjectType> {
        var s = Set<HKObjectType>()
        for m in metrics {
            switch m {
            case "steps": s.insert(HKQuantityType(.stepCount))
            case "distance": s.insert(HKQuantityType(.distanceWalkingRunning))
            case "active_calories": s.insert(HKQuantityType(.activeEnergyBurned))
            case "total_calories": s.formUnion([HKQuantityType(.activeEnergyBurned), HKQuantityType(.basalEnergyBurned)])
            case "heart_rate": s.insert(HKQuantityType(.heartRate))
            case "resting_heart_rate": s.insert(HKQuantityType(.restingHeartRate))
            case "sleep": s.insert(HKCategoryType(.sleepAnalysis))
            case "exercise": s.insert(HKObjectType.workoutType())
            case "weight": s.insert(HKQuantityType(.bodyMass))
            default: s.insert(HKQuantityType(.oxygenSaturation))
            }
        }
        return s
    }

    /// 这些类型还没问过：前台就弹授权页，后台回 permission_denied 请用户打开 Familiar
    private func authorize(_ metrics: [String]) async throws {
        // 主动上报要的步数、心率一起问，免得之后再弹一次
        let read = types(metrics).union(Self.reportTypes)
        let status = try? await store.statusForAuthorizationRequest(toShare: [], read: read)
        guard status == .shouldRequest else { return }
        guard NodeCmd.appActive else {
            throw NodeError(code: "permission_denied", message: "还没允许 Familiar 读健康数据：请用户打开 Familiar 再问一次，iPhone 会弹健康授权页。")
        }
        do {
            try await store.requestAuthorization(toShare: [], read: read)
        } catch {
            throw NodeError(code: "unavailable", message: "iPhone 没能打开健康授权页：\(error.localizedDescription)")
        }
        d.set(true, forKey: "node.health.asked")
        NodeHost.shared.changed()
        observe()
    }

    // MARK: - health.read

    private func read(_ p: [String: Any]) async throws -> [String: Any] {
        guard usable else { throw NodeError(code: "unavailable", message: "这台 iPhone 上的 Familiar 还不能读健康数据（设备不支持「健康」或这一版没开这项能力）。") }
        let metrics = try HealthArgs.metrics(p)
        let q = try HealthArgs.query(p, now: Date(), calendar: .current)
        try await consent()
        try await authorize(metrics)
        var results: [[String: Any]] = []
        var errors: [[String: Any]] = []
        for m in metrics {
            do { results.append(try await metric(m, q)) } catch { errors.append(["metric": m, "error": error.localizedDescription]) }
        }
        if results.isEmpty && !errors.isEmpty {
            throw NodeError(code: "read_failed", message: "健康数据读取失败：" + errors.map { "\($0["metric"] ?? ""): \($0["error"] ?? "")" }.joined(separator: "；"))
        }
        return ["start_date": NodeTime.iso(q.from), "end_date": NodeTime.iso(q.to), "timezone": TimeZone.current.identifier, "aggregate": q.aggregate,
                "count": results.count, "results": results, "errors": errors.isEmpty ? NSNull() : errors, "permission_note": HealthArgs.permissionNote]
    }

    private static let bpm = HKUnit.count().unitDivided(by: .minute())

    private func metric(_ m: String, _ q: HealthArgs.Query) async throws -> [String: Any] {
        switch m {
        case "steps": return q.aggregate ? try await daily(m, [.stepCount], .count(), q) : try await records(m, .stepCount, .count(), q)
        case "distance": return q.aggregate ? try await daily(m, [.distanceWalkingRunning], .meter(), q) : try await records(m, .distanceWalkingRunning, .meter(), q)
        case "active_calories": return q.aggregate ? try await daily(m, [.activeEnergyBurned], .kilocalorie(), q) : try await records(m, .activeEnergyBurned, .kilocalorie(), q)
        case "total_calories": return q.aggregate ? try await daily(m, [.activeEnergyBurned, .basalEnergyBurned], .kilocalorie(), q)
            : try await records(m, .activeEnergyBurned, .kilocalorie(), q)
        case "heart_rate": return try await discrete(m, .heartRate, Self.bpm, "bpm", q, samplesKey: "samples")
        case "resting_heart_rate": return try await discrete(m, .restingHeartRate, Self.bpm, "bpm", q, samplesKey: "records")
        case "oxygen_saturation": return try await discrete(m, .oxygenSaturation, .percent(), "percent", q, samplesKey: "records", scale: 100)
        case "weight": return try await weight(q)
        case "sleep": return try await sleep(q)
        default: return try await exercise(q)
        }
    }

    private func range(_ q: HealthArgs.Query) -> NSPredicate { HKQuery.predicateForSamples(withStart: q.from, end: q.to, options: .strictStartDate) }

    private func source(_ s: HKSample) -> String { s.sourceRevision.source.bundleIdentifier }

    /// 累计量按本地日期汇总；几种类型（总消耗 = 活动 + 基础）逐天相加
    private func daily(_ m: String, _ ids: [HKQuantityTypeIdentifier], _ unit: HKUnit, _ q: HealthArgs.Query) async throws -> [String: Any] {
        var byDay: [String: Double] = [:]
        let cal = Calendar.current
        for id in ids {
            let desc = HKStatisticsCollectionQueryDescriptor(predicate: .quantitySample(type: HKQuantityType(id), predicate: range(q)), options: .cumulativeSum,
                                                             anchorDate: cal.startOfDay(for: q.from), intervalComponents: DateComponents(day: 1))
            let c = try await desc.result(for: store)
            c.enumerateStatistics(from: q.from, to: q.to) { st, _ in
                if let v = st.sumQuantity()?.doubleValue(for: unit) { byDay[NodeTime.day(st.startDate), default: 0] += v }
            }
        }
        return HealthArgs.daily(m, byDay.keys.sorted().map { ($0, byDay[$0]!) })
    }

    private func samples(_ id: HKQuantityTypeIdentifier, _ q: HealthArgs.Query, limit: Int, newest: Bool = false, predicate: NSPredicate? = nil) async throws -> [HKQuantitySample] {
        let desc = HKSampleQueryDescriptor(predicates: [.quantitySample(type: HKQuantityType(id), predicate: predicate ?? range(q))],
                                           sortDescriptors: [SortDescriptor(\.startDate, order: newest ? .reverse : .forward)], limit: limit)
        return try await desc.result(for: store)
    }

    /// 累计量明细：{start, end, value, source}
    private func records(_ m: String, _ id: HKQuantityTypeIdentifier, _ unit: HKUnit, _ q: HealthArgs.Query) async throws -> [String: Any] {
        let rows = try await samples(id, q, limit: q.limit + 1)
        let shown = rows.prefix(q.limit).map { s -> [String: Any] in
            let v = s.quantity.doubleValue(for: unit)
            return ["start": NodeTime.iso(s.startDate), "end": NodeTime.iso(s.endDate), "value": m == "steps" ? Int(v.rounded()) as Any : HealthArgs.r1(v), "source": source(s)]
        }
        return ["metric": m, "unit": HealthArgs.unit(m), "count": shown.count, "records": shown, "truncated": rows.count > q.limit]
    }

    /// 心率 / 静息心率 / 血氧：汇总给 min / avg / max + latest，明细给 samples 或 records
    private func discrete(_ m: String, _ id: HKQuantityTypeIdentifier, _ unit: HKUnit, _ key: String, _ q: HealthArgs.Query,
                          samplesKey: String, scale: Double = 1) async throws -> [String: Any] {
        func val(_ x: Double) -> Double { HealthArgs.r1(x * scale) }
        if q.aggregate {
            let st = try await HKStatisticsQueryDescriptor(predicate: .quantitySample(type: HKQuantityType(id), predicate: range(q)),
                                                           options: [.discreteMin, .discreteAverage, .discreteMax]).result(for: store)
            let latest = try await samples(id, q, limit: 1, newest: true).first
            func opt(_ x: HKQuantity?) -> Any { x.map { val($0.doubleValue(for: unit)) as Any } ?? NSNull() }
            return ["metric": m, "unit": HealthArgs.unit(m), "min": opt(st?.minimumQuantity()), "avg": opt(st?.averageQuantity()), "max": opt(st?.maximumQuantity()),
                    "latest": latest.map { ["time": NodeTime.iso($0.startDate), key: val($0.quantity.doubleValue(for: unit))] as Any } ?? NSNull()]
        }
        let rows = try await samples(id, q, limit: q.limit + 1)
        let shown = rows.prefix(q.limit).map { ["time": NodeTime.iso($0.startDate), key: val($0.quantity.doubleValue(for: unit)), "source": source($0)] as [String: Any] }
        return ["metric": m, "unit": HealthArgs.unit(m), "count": shown.count, samplesKey: shown, "truncated": rows.count > q.limit]
    }

    private func weight(_ q: HealthArgs.Query) async throws -> [String: Any] {
        let kg = HKUnit.gramUnit(with: .kilo)
        if q.aggregate {
            let before = HKQuery.predicateForSamples(withStart: nil, end: q.to, options: [])
            let w = try await samples(.bodyMass, q, limit: 1, newest: true, predicate: before).first
            return ["metric": "weight", "unit": "kg",
                    "latest": w.map { ["time": NodeTime.iso($0.startDate), "kg": HealthArgs.r1($0.quantity.doubleValue(for: kg)), "source": source($0)] as Any } ?? NSNull(),
                    "in_range": w.map { $0.startDate >= q.from } ?? false]
        }
        let rows = try await samples(.bodyMass, q, limit: q.limit + 1)
        let shown = rows.prefix(q.limit).map { ["time": NodeTime.iso($0.startDate), "kg": HealthArgs.r1($0.quantity.doubleValue(for: kg)), "source": source($0)] as [String: Any] }
        return ["metric": "weight", "unit": "kg", "count": shown.count, "records": shown, "truncated": rows.count > q.limit]
    }

    /// 睡眠：跨午夜的那段从前一天傍晚开始，往前多查 18 小时，保留结束落在范围内的段
    private func sleep(_ q: HealthArgs.Query) async throws -> [String: Any] {
        let p = HKQuery.predicateForSamples(withStart: q.from.addingTimeInterval(-18 * 3600), end: q.to, options: [])
        let desc = HKSampleQueryDescriptor(predicates: [.categorySample(type: HKCategoryType(.sleepAnalysis), predicate: p)],
                                           sortDescriptors: [SortDescriptor(\.startDate)], limit: 5000)
        let rows = try await desc.result(for: store).map {
            SleepSessions.Sample(start: $0.startDate, end: $0.endDate, stage: SleepSessions.stage($0.value), source: source($0))
        }
        let r = SleepSessions.sessions(rows, from: q.from)
        return ["metric": "sleep", "unit": "minutes", "count": r.sessions.count, "total_minutes": r.totalMinutes, "sessions": r.sessions, "truncated": r.truncated]
    }

    private static let workoutNames: [HKWorkoutActivityType: String] = [
        .walking: "walking", .running: "running", .cycling: "biking", .hiking: "hiking", .swimming: "swimming", .yoga: "yoga", .pilates: "pilates",
        .traditionalStrengthTraining: "strength_training", .functionalStrengthTraining: "strength_training", .highIntensityIntervalTraining: "hiit",
        .elliptical: "elliptical", .rowing: "rowing_machine", .stairClimbing: "stair_climbing", .socialDance: "dancing", .cardioDance: "dancing",
        .badminton: "badminton", .basketball: "basketball", .soccer: "soccer", .tableTennis: "table_tennis", .other: "other_workout",
    ]

    private func exercise(_ q: HealthArgs.Query) async throws -> [String: Any] {
        let desc = HKSampleQueryDescriptor(predicates: [.workout(range(q))], sortDescriptors: [SortDescriptor(\.startDate)], limit: HealthArgs.maxSessions + 1)
        let rows = try await desc.result(for: store)
        var total = 0
        let list = rows.prefix(HealthArgs.maxSessions).map { w -> [String: Any] in
            let minutes = Int(w.duration / 60)
            total += minutes
            return ["type": Self.workoutNames[w.workoutActivityType] ?? "type_\(w.workoutActivityType.rawValue)", "title": NSNull(),
                    "start": NodeTime.iso(w.startDate), "end": NodeTime.iso(w.endDate), "duration_minutes": minutes, "source": source(w)]
        }
        return ["metric": "exercise", "unit": "minutes", "count": list.count, "total_minutes": total, "sessions": list, "truncated": rows.count > HealthArgs.maxSessions]
    }

    // MARK: - 主动上报（health 源）

    private var mark: HealthMark {
        get { d.data(forKey: "node.health.mark").flatMap { try? JSONDecoder().decode(HealthMark.self, from: $0) } ?? HealthMark() }
        set { d.set(try? JSONEncoder().encode(newValue), forKey: "node.health.mark") }
    }
    private var baselined = false

    /// 步数、心率有新样本时 HealthKit 叫醒 Familiar（App 没在跑也会被拉起来，每小时最多一次）
    private func observe() {
        guard usable, asked, consented, !observing else { return }
        observing = true
        for t in Self.reportTypes {
            store.enableBackgroundDelivery(for: t, frequency: .hourly) { ok, error in
                if !ok { NSLog("健康后台推送没开成：\(error?.localizedDescription ?? "")") }
            }
            let q = HKObserverQuery(sampleType: t, predicate: nil) { _, done, error in
                guard error == nil else { done(); return }
                Task { @MainActor in
                    await HealthNode.shared.tick()
                    done()
                }
            }
            store.execute(q)
            queries.append(q)
        }
    }

    /// 读今天步数和最近 24 小时最新的心率，变了才排进 health 源发出去；每次启动后第一轮只记水位
    func tick() async {
        guard consented else { return }
        let now = Date(), cal = Calendar.current
        let midnight = cal.startOfDay(for: now)
        let q = HealthArgs.Query(from: midnight, to: now, aggregate: true, limit: 1)
        let steps = try? await HKStatisticsQueryDescriptor(predicate: .quantitySample(type: HKQuantityType(.stepCount), predicate: range(q)), options: .cumulativeSum)
            .result(for: store)?.sumQuantity()?.doubleValue(for: .count())
        let hrQ = HealthArgs.Query(from: now.addingTimeInterval(-86_400), to: now, aggregate: true, limit: 1)
        let hr = (try? await samples(.heartRate, hrQ, limit: 1, newest: true))?.first.map { (at: $0.startDate, bpm: $0.quantity.doubleValue(for: Self.bpm)) }
        var m = mark
        let rows = m.report(day: NodeTime.day(now), midnight: midnight, now: now, steps: steps ?? (now > midnight ? 0 : nil), heartRate: hr, baseline: !baselined)
        mark = m
        baselined = true
        guard !rows.isEmpty else { return }
        DataSync.shared.enqueue("health", rows)
        _ = try? await NodeWake.shared.with(timeout: 20) { link in await DataSync.shared.flush(link) }
    }
}
