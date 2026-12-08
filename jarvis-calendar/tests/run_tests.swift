import Foundation

@main
struct RelayTests {
    static func main() throws {
        let files = FileManager.default
        let root = files.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        let requests = root.appendingPathComponent("requests", isDirectory: true)
        let results = root.appendingPathComponent("results", isDirectory: true)
        try files.createDirectory(at: requests, withIntermediateDirectories: true)
        defer { try? files.removeItem(at: root) }

        let baseTime = "2026-11-29T12:00:00+09:00"
        assert(RelayTime.parse("2026-02-30T12:00:00+09:00") == nil)
        assert(RelayTime.parse("2026-11-29T12:00:00Z") == nil)
        assert(RelayTime.parse("2026-11-29T12:00:00.1+09:00")! < RelayTime.parse("2026-11-29T12:00:00.2+09:00")!)
        // 종일 일정 종료: EventKit의 23:59:59도, 이미 자정인 값도 다음 날 자정으로 맞춘다.
        let nextMidnight = RelayTime.parse("2026-12-05T00:00:00+09:00")!
        assert(RelayTime.allDayEnd(RelayTime.parse("2026-12-04T23:59:59+09:00")!) == nextMidnight)
        assert(RelayTime.allDayEnd(nextMidnight) == nextMidnight)
        // 종일 요청의 자정 검사: KST 자정만 받는다(소수 초·UTC 자정은 아니다).
        assert(RelayTime.isMidnight(nextMidnight))
        assert(!RelayTime.isMidnight(RelayTime.parse("2026-12-05T00:00:00.5+09:00")!))
        assert(!RelayTime.isMidnight(RelayTime.parse("2026-12-05T09:00:00+09:00")!))
        // 같은 일정 판정: 종일 일정은 EventKit의 23:59:59 종료와 요청의 다음 날 자정을 같게 본다.
        let dayStart = RelayTime.parse("2026-12-04T00:00:00+09:00")!
        let kitEnd = RelayTime.parse("2026-12-04T23:59:59+09:00")!
        assert(EventKey(title: "휴가", start: dayStart, end: kitEnd, allDay: true)
               == EventKey(title: "휴가", start: dayStart, end: nextMidnight, allDay: true))
        assert(EventKey(title: "휴가", start: dayStart, end: nextMidnight, allDay: true)
               != EventKey(title: "휴가 ", start: dayStart, end: nextMidnight, allDay: true))
        assert(EventKey(title: "휴가", start: dayStart, end: nextMidnight, allDay: true)
               != EventKey(title: "휴가", start: dayStart, end: nextMidnight, allDay: false))
        assert(EventKey(title: "회의", start: dayStart, end: kitEnd, allDay: false)
               != EventKey(title: "회의", start: dayStart, end: nextMidnight, allDay: false))
        let startTime = RelayTime.parse(baseTime)!
        let now = Date(timeIntervalSince1970: floor(Date().timeIntervalSince1970))

        let prefix = "00000000" + "0000" + "4000" + "8000" + "00000000000"
        let late = prefix + "1"
        let early = prefix + "2"
        let calendars = prefix + "3"
        let list = prefix + "4"
        let wide = prefix + "5"
        let invalid = prefix + "6"
        let missing = prefix + "7"
        let retry = prefix + "8"
        let denied = prefix + "9"
        let allDay = prefix + "a"
        let offMidnight = prefix + "b"

        func write(_ id: String, _ operation: String, created: String? = nil,
                   extra: [String: Any] = [:]) throws {
            var fields: [String: Any] = ["v": 1, "id": id, "op": operation, "created_at": created ?? baseTime]
            fields.merge(extra) { _, replacement in replacement }
            let data = try JSONSerialization.data(withJSONObject: fields)
            try data.write(to: requests.appendingPathComponent(id + ".json"))
        }

        func result(_ id: String) throws -> [String: Any] {
            let data = try Data(contentsOf: results.appendingPathComponent(id + ".json"))
            return try JSONSerialization.jsonObject(with: data) as! [String: Any]
        }

        var logs: [String] = []
        var handled: [String] = []
        let queue = RequestQueue(root: root, log: { logs.append($0) })
        let handle: (RelayRequest.Operation) -> RelayReply = { operation in
            switch operation {
            case .calendars:
                handled.append("calendars")
                return .calendars([["title": "테스트", "writable": true, "is_default": true]])
            case .list(let start, let end):
                assert(start == startTime && end.timeIntervalSince(start) == 31 * 86_400)
                handled.append("list")
                return .events([["location": NSNull()]])
            case .add(let title, let start, let end, let allDay, let calendar, let location, let notes):
                assert(end > start && allDay == (title == "종일 일정") && calendar == nil
                       && location == nil && notes == nil)
                handled.append(title)
                return .event(["title": title, "start": RelayTime.format(start),
                               "end": RelayTime.format(end), "all_day": allDay, "calendar": "테스트"])
            }
        }

        try write(retry, "calendars")
        queue.poll(now: now, hasPermission: { true }, handle: handle)
        assert(handled == ["calendars"])
        assert(files.fileExists(atPath: requests.appendingPathComponent(retry + ".json").path))
        try files.createDirectory(at: results, withIntermediateDirectories: true)
        queue.poll(now: now, hasPermission: { true }, handle: handle)
        assert(handled == ["calendars"])
        let retried = try result(retry)
        assert(retried["ok"] as? Bool == true)
        handled.removeAll()

        let old = results.appendingPathComponent("old.json")
        try Data().write(to: old)
        try files.setAttributes([.modificationDate: now.addingTimeInterval(-86_401)], ofItemAtPath: old.path)
        let recent = results.appendingPathComponent("recent.json")
        try Data().write(to: recent)
        try files.setAttributes([.modificationDate: now.addingTimeInterval(-86_400)], ofItemAtPath: recent.path)

        var add: [String: Any] = [
            "title": "일정 제목 늦음", "start": baseTime, "end": "2026-11-29T13:00:00+09:00",
            "all_day": false, "calendar": NSNull(), "location": NSNull(), "notes": NSNull()
        ]
        try write(late, "add", created: "2026-11-29T11:00:00.2+09:00", extra: add)
        add["title"] = "일정 제목 이름"
        try write(early, "add", created: "2026-11-29T11:00:00.1+09:00", extra: add)
        try write(calendars, "calendars")
        try write(list, "list", extra: ["start": baseTime, "end": "2026-12-30T12:00:00+09:00"])
        try write(wide, "list", extra: ["start": baseTime, "end": "2026-12-30T12:00:01+09:00"])
        add["all_day"] = 1
        try write(invalid, "add", extra: add)
        add["all_day"] = false
        add["notes"] = nil
        try write(missing, "add", extra: add)
        add.merge(["title": "종일 일정", "all_day": true, "notes": NSNull(),
                   "start": "2026-12-25T00:00:00+09:00", "end": "2026-12-26T00:00:00+09:00"]) { $1 }
        try write(allDay, "add", extra: add)
        add["end"] = "2026-12-25T23:59:59+09:00"
        try write(offMidnight, "add", extra: add)
        try Data("{".utf8).write(to: requests.appendingPathComponent("broken.json"))
        try Data().write(to: requests.appendingPathComponent(".tmp-unpublished"))

        queue.poll(now: now, hasPermission: { true }, handle: handle)
        try write(denied, "calendars")
        queue.poll(now: now, hasPermission: { false }, handle: handle)
        assert(handled == ["일정 제목 이름", "일정 제목 늦음", "calendars", "list", "종일 일정"])
        let published = try result(early)
        let event = published["event"] as? [String: Any]
        assert(published["v"] as? Int == 1 && published["id"] as? String == early)
        assert(event?["title"] as? String == "일정 제목 이름")
        assert(event?["start"] as? String == "2026-11-29T12:00:00.000+09:00")
        let available = try result(calendars)
        assert((available["calendars"] as? [[String: Any]])?.first?["is_default"] as? Bool == true)
        for (id, code) in [(denied, "no_permission"), (wide, "too_wide"),
                           (invalid, "bad_request"), (missing, "bad_request"),
                           (offMidnight, "bad_request")] {
            let failure = try result(id)
            assert(failure["ok"] as? Bool == false && failure["error"] as? String == code)
            let detail = failure["detail"] as? String
            assert(detail?.isEmpty == false && detail?.contains("\n") == false)
        }
        let eventList = try result(list)
        assert((eventList["events"] as? [[String: Any]])?.first?["location"] is NSNull)

        let remaining = try files.contentsOfDirectory(atPath: requests.path)
        assert(Set(remaining) == Set(["bad", ".tmp-unpublished"]))
        assert(files.fileExists(atPath: requests.appendingPathComponent("bad/broken.json").path))
        assert(!files.fileExists(atPath: old.path) && files.fileExists(atPath: recent.path))
        assert(!files.fileExists(atPath: results.appendingPathComponent(".tmp-" + early).path))
        let attributes = try files.attributesOfItem(atPath: results.appendingPathComponent(early + ".json").path)
        assert((attributes[.posixPermissions] as? NSNumber)?.intValue == 0o664)
        assert(logs.allSatisfy { !$0.contains("일정 제목") && !$0.contains("\n") })
        print("자체 시험 통과")
    }
}
