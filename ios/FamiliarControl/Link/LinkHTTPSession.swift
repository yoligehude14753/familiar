// 镜像下载的传输层：URLSession 数据任务，收到一块就追加进文件（断了已收的留着），带 Range 续传。
// 20 秒没收到新字节就算断（国内连 GitHub 常常不是断而是卡住），DiskImage.ensure 会换下一个源接着续。
import Foundation

final class LinkHTTPSession: NSObject, LinkHTTP, URLSessionDataDelegate, @unchecked Sendable {
    static let idleTimeout: TimeInterval = 20

    private final class Job {
        let file: FileHandle
        let start: Int64
        var written: Int64 = 0
        var status = 0
        let progress: @Sendable (Int64) -> Void
        let done: CheckedContinuation<Int, Error>
        init(file: FileHandle, start: Int64, progress: @escaping @Sendable (Int64) -> Void, done: CheckedContinuation<Int, Error>) {
            self.file = file; self.start = start; self.progress = progress; self.done = done
        }
    }

    private let lock = NSLock()
    private var jobs: [Int: Job] = [:]
    private lazy var session: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = Self.idleTimeout
        cfg.timeoutIntervalForResource = 30 * 60
        cfg.waitsForConnectivity = false
        return URLSession(configuration: cfg, delegate: self, delegateQueue: nil)
    }()

    func append(_ url: URL, from offset: Int64, into file: URL, progress: @escaping @Sendable (Int64) -> Void) async throws -> Int {
        let fm = FileManager.default
        if !fm.fileExists(atPath: file.path) { fm.createFile(atPath: file.path, contents: nil) }
        let handle = try FileHandle(forWritingTo: file)
        var request = URLRequest(url: url)
        if offset > 0 { request.setValue("bytes=\(offset)-", forHTTPHeaderField: "Range") }
        return try await withCheckedThrowingContinuation { done in
            let task = session.dataTask(with: request)
            lock.withLock { jobs[task.taskIdentifier] = Job(file: handle, start: offset, progress: progress, done: done) }
            task.resume()
        }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        guard let job = lock.withLock({ jobs[dataTask.taskIdentifier] }) else { completionHandler(.cancel); return }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        job.status = status
        do {
            switch status {
            case 206: try job.file.seek(toOffset: UInt64(job.start))
            case 200: try job.file.truncate(atOffset: 0)  // 不认 Range：从头写
            default: completionHandler(.cancel); return
            }
            completionHandler(.allow)
        } catch {
            completionHandler(.cancel)
        }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard let job = lock.withLock({ jobs[dataTask.taskIdentifier] }) else { return }
        do {
            try job.file.write(contentsOf: data)
            job.written += Int64(data.count)
            job.progress((job.status == 206 ? job.start : 0) + job.written)
        } catch {
            dataTask.cancel()
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let job = lock.withLock({ jobs.removeValue(forKey: task.taskIdentifier) }) else { return }
        try? job.file.synchronize()
        try? job.file.close()
        if job.status != 0 && job.status != 200 && job.status != 206 {
            job.done.resume(returning: job.status)
        } else if let error {
            job.done.resume(throwing: error)
        } else {
            job.done.resume(returning: job.status)
        }
    }
}
