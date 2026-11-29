import Foundation

final class RequestQueue {
    private let files = FileManager.default
    private let requests: URL
    private let results: URL
    private let decoder = JSONDecoder()
    private let log: (String) -> Void
    private var pending: [URL: RelayReply] = [:]

    init(root: URL, log: @escaping (String) -> Void) {
        requests = root.appendingPathComponent("requests", isDirectory: true)
        results = root.appendingPathComponent("results", isDirectory: true)
        self.log = log
        decoder.dateDecodingStrategy = .custom { decoder in
            let value = try decoder.singleValueContainer().decode(String.self)
            guard let date = RelayTime.parse(value) else { throw RelayError.badRequest }
            return date
        }
    }

    func poll(now: Date, hasPermission: () -> Bool, handle: (RelayRequest.Operation) -> RelayReply) {
        do {
            let entries = try files.contentsOfDirectory(
                at: requests, includingPropertiesForKeys: [.isRegularFileKey],
                options: [.skipsHiddenFiles]
            )
            let present = Set(entries)
            pending = pending.filter { present.contains($0.key) }
            let queue = entries.compactMap { file -> (file: URL, request: RelayRequest?)? in
                guard file.pathExtension == "json" else { return nil }
                do {
                    guard try file.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile == true
                    else { return nil }
                    let data = try Data(contentsOf: file)
                    return (file, try? decoder.decode(RelayRequest.self, from: data))
                } catch {
                    log("요청 파일을 읽지 못했습니다.")
                    return nil
                }
            }.sorted {
                switch ($0.request?.createdAt, $1.request?.createdAt) {
                case let (left?, right?) where left != right: return left < right
                case (_?, nil): return true
                case (nil, _?): return false
                default: return $0.file.lastPathComponent < $1.file.lastPathComponent
                }
            }

            for (file, request) in queue where files.fileExists(atPath: file.path) {
                do {
                    guard let request, let id = request.id else {
                        let bad = requests.appendingPathComponent("bad", isDirectory: true)
                        if !files.fileExists(atPath: bad.path) {
                            try files.createDirectory(at: bad, withIntermediateDirectories: false)
                            try files.setAttributes([.posixPermissions: 0o2775], ofItemAtPath: bad.path)
                        }
                        var destination = bad.appendingPathComponent(file.lastPathComponent)
                        if files.fileExists(atPath: destination.path) {
                            destination = bad.appendingPathComponent(UUID().uuidString + ".json")
                        }
                        try files.moveItem(at: file, to: destination)
                        log("식별자를 읽을 수 없는 요청을 격리했습니다.")
                        continue
                    }
                    let result = results.appendingPathComponent(id + ".json")
                    if !files.fileExists(atPath: result.path) {
                        let reply: RelayReply
                        if let cached = pending[file] {
                            reply = cached
                        } else if file.deletingPathExtension().lastPathComponent != id {
                            reply = .failure(.badRequest)
                        } else {
                            switch request.operation {
                            case .failure(let error): reply = .failure(error)
                            case .success(_) where !hasPermission(): reply = .failure(.noPermission)
                            case .success(.list(let start, let end)) where end.timeIntervalSince(start) > 31 * 86_400:
                                reply = .failure(.tooWide)
                            case .success(let operation): reply = handle(operation)
                            }
                        }
                        // 파일 쓰기를 재시도할 때 EventKit 저장이 다시 실행되지 않게 한다.
                        pending[file] = reply
                        let temporary = results.appendingPathComponent(".tmp-" + id)
                        try reply.json(id: id).write(to: temporary, options: .atomic)
                        try files.setAttributes([.posixPermissions: 0o664], ofItemAtPath: temporary.path)
                        try files.moveItem(at: temporary, to: result)
                        log(reply.logMessage)
                    }
                    pending[file] = nil
                    try files.removeItem(at: file)
                } catch {
                    log("요청 파일 처리를 마치지 못했습니다.")
                }
            }
        } catch {
            log("요청 폴더를 읽지 못했습니다.")
        }

        do {
            let cutoff = now.addingTimeInterval(-86_400)
            let entries = try files.contentsOfDirectory(
                at: results, includingPropertiesForKeys: [.isRegularFileKey, .contentModificationDateKey]
            )
            for file in entries {
                do {
                    let values = try file.resourceValues(forKeys: [.isRegularFileKey, .contentModificationDateKey])
                    if values.isRegularFile == true, let modified = values.contentModificationDate, modified < cutoff {
                        try files.removeItem(at: file)
                    }
                } catch {
                    log("오래된 결과 파일을 정리하지 못했습니다.")
                }
            }
        } catch {
            log("결과 폴더를 읽지 못했습니다.")
        }
    }
}
