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
        // update 칸 합치기: 받은 제목과 바뀐 시간만 검사하고, 기존 종일 종료(23:59:59)는 다음 날 자정으로 본다.
        let ten = RelayTime.parse("2026-12-04T10:00:00+09:00")!
        let elevenThirty = RelayTime.parse("2026-12-04T11:30:00+09:00")!
        let timedNow = EventKey(title: "회의", start: ten, end: elevenThirty, allDay: false)
        let allDayNow = EventKey(title: "휴가", start: dayStart, end: kitEnd, allDay: true)
        func merge(_ changes: EventChanges, _ current: EventKey) -> EventKey? {
            try? changes.merged(onto: current)
        }
        assert(merge(EventChanges(title: "회의 변경"), timedNow)
               == EventKey(title: "회의 변경", start: ten, end: elevenThirty, allDay: false))
        assert(merge(EventChanges(title: ""), timedNow) == nil)
        assert(merge(EventChanges(title: String(repeating: "가", count: 201)), timedNow) == nil)
        assert(merge(EventChanges(title: String(repeating: "가", count: 200)), timedNow) != nil)
        let longTitle = EventKey(title: String(repeating: "가", count: 300), start: ten, end: elevenThirty, allDay: false)
        assert(merge(EventChanges(end: RelayTime.parse("2026-12-04T12:00:00+09:00")!), longTitle) != nil)
        assert(merge(EventChanges(start: elevenThirty), timedNow) == nil)
        assert(merge(EventChanges(end: ten), timedNow) == nil)
        assert(merge(EventChanges(start: RelayTime.parse("2026-12-04T09:00:00+09:00")!), timedNow)
               == EventKey(title: "회의", start: RelayTime.parse("2026-12-04T09:00:00+09:00")!,
                           end: elevenThirty, allDay: false))
        assert(merge(EventChanges(allDay: true), timedNow) == nil)
        let almostDay = EventKey(title: "회의", start: dayStart,
                                 end: RelayTime.parse("2026-12-04T23:00:00+09:00")!, allDay: false)
        assert(merge(EventChanges(allDay: true), almostDay) == nil)
        assert(merge(EventChanges(start: dayStart, end: nextMidnight, allDay: true), timedNow)
               == EventKey(title: "회의", start: dayStart, end: nextMidnight, allDay: true))
        assert(merge(EventChanges(allDay: false), allDayNow)
               == EventKey(title: "휴가", start: dayStart, end: nextMidnight, allDay: false))
        assert(merge(EventChanges(title: "긴 휴가", end: RelayTime.parse("2026-12-07T00:00:00+09:00")!), allDayNow)
               == EventKey(title: "긴 휴가", start: dayStart,
                           end: RelayTime.parse("2026-12-07T00:00:00+09:00")!, allDay: true))
        assert(merge(EventChanges(start: RelayTime.parse("2026-12-04T09:00:00+09:00")!), allDayNow) == nil)
        assert(EventChanges().isEmpty && !EventChanges(location: .some(nil)).isEmpty
               && !EventChanges(notes: "메모").isEmpty)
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
        var updates: [String: EventChanges] = [:]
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
            case .update(let eventID, let changes):
                handled.append("update " + eventID)
                updates[eventID] = changes
                return .event(["id": eventID, "title": changes.title ?? "그대로", "start": baseTime,
                               "end": "2026-11-29T13:00:00+09:00", "all_day": false, "calendar": "테스트"])
            case .delete(let eventID):
                handled.append("delete " + eventID)
                if eventID == "없는 일정" { return .failure(.notFound) }
                if eventID == "읽기 전용 일정" { return .failure(.calendarReadonly) }
                return .deleted(["id": eventID, "title": "지운 일정", "start": baseTime,
                                 "end": "2026-11-29T13:00:00+09:00"])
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

        // update·delete 해석과 오류 코드.
        handled.removeAll()
        let other = "00000000" + "0000" + "4000" + "9000" + "00000000000"
        let longID = String(repeating: "e", count: 512)
        let changed = other + "0", cleared = other + "1", deleted = other + "2", gone = other + "3"
        let locked = other + "4", longest = other + "5", noChange = other + "6", onlyCalendar = other + "7"
        let emptyID = other + "8", tooLongID = other + "9", numberID = other + "a", noID = other + "b"
        let nullTitle = other + "c", badStart = other + "d", textAllDay = other + "e", longUpdate = other + "f"
        let minute = "2026-11-29T10:00:00"
        func at(_ second: Int) -> String { minute + String(format: ".%03d", second) + "+09:00" }
        try write(changed, "update", created: at(0), extra: [
            "event_id": "일정-1", "title": "새 제목", "start": "2026-11-30T09:00:00+09:00",
            "end": "2026-11-30T10:00:00+09:00", "all_day": false])
        try write(cleared, "update", created: at(1), extra: [
            "event_id": "일정-2", "location": NSNull(), "notes": "메모"])
        try write(deleted, "delete", created: at(2), extra: ["event_id": "일정-3"])
        try write(gone, "delete", created: at(3), extra: ["event_id": "없는 일정"])
        try write(locked, "delete", created: at(4), extra: ["event_id": "읽기 전용 일정"])
        try write(longest, "delete", created: at(5), extra: ["event_id": longID])
        try write(longUpdate, "update", created: at(6), extra: [
            "event_id": "일정-4", "title": String(repeating: "가", count: 201)])
        try write(noChange, "update", extra: ["event_id": "일정-5"])
        try write(onlyCalendar, "update", extra: ["event_id": "일정-5", "calendar": "업무"])
        try write(emptyID, "delete", extra: ["event_id": ""])
        try write(tooLongID, "delete", extra: ["event_id": longID + "e"])
        try write(numberID, "update", extra: ["event_id": 5, "title": "제목"])
        try write(noID, "update", extra: ["title": "제목"])
        try write(nullTitle, "update", extra: ["event_id": "일정-6", "title": NSNull()])
        try write(badStart, "update", extra: ["event_id": "일정-6", "start": "2026-11-30T09:00:00Z"])
        try write(textAllDay, "update", extra: ["event_id": "일정-6", "all_day": "true"])
        queue.poll(now: now, hasPermission: { true }, handle: handle)
        // 제목 길이는 기존 값과 합칠 때 CalendarAccess가 EventChanges.merged로 검사한다.
        assert(handled == ["update 일정-1", "update 일정-2", "delete 일정-3", "delete 없는 일정",
                           "delete 읽기 전용 일정", "delete " + longID, "update 일정-4"])
        let first = updates["일정-1"]!
        assert(first.title == "새 제목" && first.allDay == false && first.location == nil && first.notes == nil
               && first.start == RelayTime.parse("2026-11-30T09:00:00+09:00")
               && first.end == RelayTime.parse("2026-11-30T10:00:00+09:00"))
        let second = updates["일정-2"]!
        assert(second.title == nil && !second.changesTime)
        if case .some(.none) = second.location {} else { assertionFailure("location null은 지우기") }
        if case .some(.some("메모")) = second.notes {} else { assertionFailure("notes 값 바꾸기") }
        assert(updates["일정-4"]?.title?.count == 201)
        let updated = try result(changed)
        assert(updated["ok"] as? Bool == true
               && (updated["event"] as? [String: Any])?["id"] as? String == "일정-1")
        let removed = try result(deleted)
        let removedEvent = removed["deleted"] as? [String: Any]
        assert(removed["ok"] as? Bool == true && removed["event"] == nil
               && removedEvent?["id"] as? String == "일정-3" && removedEvent?["title"] as? String == "지운 일정")
        let longestResult = try result(longest)
        assert(longestResult["ok"] as? Bool == true)
        for (id, code) in [(gone, "not_found"), (locked, "calendar_readonly"), (noChange, "bad_request"),
                           (onlyCalendar, "bad_request"), (emptyID, "bad_request"), (tooLongID, "bad_request"),
                           (numberID, "bad_request"), (noID, "bad_request"), (nullTitle, "bad_request"),
                           (badStart, "bad_request"), (textAllDay, "bad_request")] {
            let failure = try result(id)
            assert(failure["ok"] as? Bool == false && failure["error"] as? String == code)
            let detail = failure["detail"] as? String
            assert(detail?.isEmpty == false && detail?.contains("\n") == false)
        }
        let left = try files.contentsOfDirectory(atPath: requests.path)
        assert(Set(left) == Set(["bad", ".tmp-unpublished"]))

        assert(logs.allSatisfy { !$0.contains("일정 제목") && !$0.contains("새 제목") && !$0.contains("\n") })
        print("자체 시험 통과")
    }
}
