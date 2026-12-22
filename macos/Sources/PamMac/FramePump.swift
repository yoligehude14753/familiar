import Foundation

/// 长连接收帧（CoreClient 用）：收帧回调里立刻挂上下一次 receive，帧按到达顺序排进流里，由调用方在自己的线程上逐帧处理。
///
/// 为什么要这样：URLSessionWebSocketTask 只在挂着 receive 时才持续读连接、才自动回协议级 PONG（交出一帧之后、没挂下一次时它至多再读一次）。
/// 以前是主线程处理完一帧才挂下一次，主线程一忙（界面、网页进程、大命令）连接就没人读，Core 的 PING 得不到回音，
/// 连着几次之后这台一直开着的 Mac 被判成没响应。
/// 现在读连接和回 PONG 只靠 URLSession 自己的后台队列，不经主线程；帧的处理仍在主线程、仍按到达顺序（Noise 解密依赖顺序）。
/// 回归测试：macos/scripts/test_frame_pump.sh
enum FramePump {
    typealias Frame = Result<URLSessionWebSocketTask.Message, Error>

    /// 开始收帧。收到失败（连接断开 / 被取消）后把这一帧也交出去，然后流结束。
    static func frames(_ task: URLSessionWebSocketTask) -> AsyncStream<Frame> {
        AsyncStream { feed in arm(task, feed) }
    }

    private static func arm(_ task: URLSessionWebSocketTask, _ feed: AsyncStream<Frame>.Continuation) {
        task.receive { result in
            feed.yield(result)
            if case .success = result { arm(task, feed) } else { feed.finish() }
        }
    }
}
