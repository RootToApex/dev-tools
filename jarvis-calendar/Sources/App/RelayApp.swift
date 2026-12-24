import Foundation

@main
struct RelayApp {
    static func main() {
        let files = FileManager.default
        let logs = files.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs", isDirectory: true)
        let logFile = logs.appendingPathComponent("jarvis-calendar-relay.log")

        let log: (String) -> Void = { message in
            let line = Data((RelayTime.format(Date()) + " " + message + "\n").utf8)
            do {
                if !files.fileExists(atPath: logFile.path) {
                    try files.createDirectory(at: logs, withIntermediateDirectories: true)
                    _ = files.createFile(atPath: logFile.path, contents: nil)
                }
                let handle = try FileHandle(forWritingTo: logFile)
                defer { try? handle.close() }
                try handle.seekToEnd()
                try handle.write(contentsOf: line)
            } catch {
                try? FileHandle.standardError.write(contentsOf: line)
            }
        }

        guard #available(macOS 14.0, *) else {
            log("macOS 14 이상이 필요합니다.")
            return
        }
        let sharedPath = ProcessInfo.processInfo.environment["JARVIS_CALENDAR_DIR"]
        let root = URL(fileURLWithPath: sharedPath ?? "/Users/Shared/jarvis-calendar", isDirectory: true)
        let queue = RequestQueue(root: root, log: log)
        let calendar = CalendarAccess()
        calendar.requestPermission()
        log("캘린더 중계를 시작했습니다.")

        let timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { _ in
            queue.poll(now: Date(), hasPermission: { calendar.hasFullAccess }, handle: calendar.handle)
        }
        timer.fire()
        RunLoop.current.run()
    }
}
