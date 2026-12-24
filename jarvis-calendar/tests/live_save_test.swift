import EventKit
import Foundation

/// 실제 EventKit 저장 시험. 임시 캘린더를 만들어 그 안에만 쓰고, 끝나면 실패해도 임시 캘린더를 지운다.
/// 요청은 요청 프로그램과 같은 JSON 파일로 임시 공유 폴더에 넣고 RequestQueue와 CalendarAccess의 add·list·update·delete 경로로 처리한다.
/// update·delete는 이 시험이 임시 캘린더에 넣은 일정의 id만 쓰고, 보내기 전에 그 id가 임시 캘린더 일정인지 확인한다.
@main
struct LiveSaveTest {
    static func main() {
        guard #available(macOS 14.0, *) else {
            print("macOS 14 이상이 필요합니다.")
            exit(1)
        }
        exit(run() ? 0 : 1)
    }

    @available(macOS 14.0, *)
    static func run() -> Bool {
        // 터미널에서 바로 실행하면 권한은 터미널 앱의 것을 쓴다. 번들 밖에는 권한 설명 문구가 없으니 요청하지 않고 멈춘다.
        if EKEventStore.authorizationStatus(for: .event) != .fullAccess, Bundle.main.bundleIdentifier == nil {
            print("이 터미널에 캘린더 전체 접근 권한이 없어 멈춥니다. ./live_save_test.sh --app 으로 실행하세요.")
            return false
        }
        if EKEventStore.authorizationStatus(for: .event) != .fullAccess {
            let asking = EKEventStore()
            let answered = DispatchSemaphore(value: 0)
            asking.requestFullAccessToEvents { _, _ in answered.signal() }
            _ = answered.wait(timeout: .now() + 120)
        }
        let status = EKEventStore.authorizationStatus(for: .event)
        guard status == .fullAccess else {
            print("캘린더 전체 접근 권한이 없어 멈춥니다(상태 \(status.rawValue)). 임시 캘린더를 만들지 않았습니다.")
            return false
        }

        let store = EKEventStore()
        let name = "중계 시험 " + UUID().uuidString.prefix(8).lowercased()
        guard !store.calendars(for: .event).contains(where: { $0.title == name }) else {
            print("같은 이름의 캘린더가 이미 있어 멈춥니다.")
            return false
        }
        var sources: [EKSource] = store.sources.filter { $0.sourceType == .local }
        if let fallback = store.defaultCalendarForNewEvents?.source,
           !sources.contains(where: { $0.sourceIdentifier == fallback.sourceIdentifier }) {
            sources.append(fallback)
        }
        var created: EKCalendar?
        for source in sources {
            let calendar = EKCalendar(for: .event, eventStore: store)
            calendar.title = name
            calendar.source = source
            do {
                try store.saveCalendar(calendar, commit: true)
                created = calendar
                print("임시 캘린더 생성: \(name) (원본 종류 \(source.sourceType.rawValue), 0=로컬)")
                break
            } catch {
                print("원본 종류 \(source.sourceType.rawValue)에 캘린더를 만들지 못했습니다.")
            }
        }
        guard let temporary = created else {
            print("임시 캘린더를 만들 수 있는 원본이 없어 멈춥니다.")
            return false
        }
        let temporaryID = temporary.calendarIdentifier
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("relay-live-" + UUID().uuidString, isDirectory: true)

        var failures = 0
        func check(_ passed: Bool, _ message: String) {
            print((passed ? "통과: " : "실패: ") + message)
            if !passed { failures += 1 }
        }

        var seriesID: String?
        defer {
            try? FileManager.default.removeItem(at: root)
            do {
                try store.removeCalendar(temporary, commit: true)
            } catch {
                print("임시 캘린더 삭제 실패")
            }
            // 생성 저장소와 새 저장소 양쪽으로 센다. 새 저장소가 캘린더를 하나도 못 읽으면 그 수는 믿지 않는다.
            let reader = EKEventStore()
            withExtendedLifetime(reader) {
                let readable = !reader.calendars(for: .event).isEmpty
                let remaining = [store, reader].map { kit in
                    kit.calendars(for: .event).filter { $0.calendarIdentifier == temporaryID || $0.title == name }.count
                }.max() ?? 0
                print("임시 캘린더 삭제 확인: 같은 식별자·이름의 캘린더 \(remaining)개 남음"
                      + (readable ? "" : " (새 저장소가 캘린더를 읽지 못해 생성 저장소로만 셈)"))
                if let seriesID {
                    let found = store.event(withIdentifier: seriesID) != nil || reader.event(withIdentifier: seriesID) != nil
                    print("임시 캘린더 삭제 확인: 시험 반복 일정 \(found ? "남음" : "없음")")
                }
            }
        }

        let visible = EKEventStore().calendars(for: .event).filter { $0.title == name }
        guard visible.count == 1, visible[0].calendarIdentifier == temporaryID else {
            print("임시 캘린더가 이름으로 하나만 보이지 않아 쓰기 전에 멈춥니다.")
            return false
        }

        do {
            for folder in ["requests", "results"] {
                try FileManager.default.createDirectory(
                    at: root.appendingPathComponent(folder, isDirectory: true), withIntermediateDirectories: true)
            }
        } catch {
            print("임시 공유 폴더를 만들지 못했습니다.")
            return false
        }

        /// 운영 중계처럼 EventKit 저장소 하나를 계속 쓴다. 한 프로세스에서 새 저장소로 저장을 거듭하면
        /// 어느 순간부터 새로 만든 저장소가 캘린더를 하나도 못 읽는다(같은 저장소로 거듭 저장하면 그대로).
        /// 중계 재시작은 부를 때마다 새 큐로 흉내 낸다. op가 없으면 add로 보낸다.
        let relayStore = EKEventStore()
        func send(_ requests: [[String: Any]]) -> [[String: Any]] {
            let access = CalendarAccess(store: relayStore)
            let queue = RequestQueue(root: root, log: { print("중계 로그: " + $0) })
            var ids: [String] = []
            for (offset, fields) in requests.enumerated() {
                let id = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
                ids.append(id)
                var payload: [String: Any] = [
                    "v": 1, "id": id, "op": "add",
                    "created_at": RelayTime.format(Date().addingTimeInterval(Double(offset) / 1000))
                ]
                if fields["op"] == nil {
                    payload.merge(["calendar": name, "location": NSNull(), "notes": NSNull()]) { $1 }
                }
                payload.merge(fields) { $1 }
                let file = root.appendingPathComponent("requests/" + id + ".json")
                try? JSONSerialization.data(withJSONObject: payload).write(to: file)
            }
            queue.poll(now: Date(), hasPermission: { access.hasFullAccess }, handle: access.handle)
            return ids.map { id in
                let file = root.appendingPathComponent("results/" + id + ".json")
                guard let data = try? Data(contentsOf: file),
                      let result = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
                else { return [:] }
                return result
            }
        }

        func events() -> [EKEvent] {
            let reader = EKEventStore()
            guard let calendar = reader.calendar(withIdentifier: temporaryID) else { return [] }
            let range = reader.predicateForEvents(
                withStart: RelayTime.parse("2027-01-01T00:00:00+09:00")!,
                end: RelayTime.parse("2027-02-01T00:00:00+09:00")!, calendars: [calendar])
            return reader.events(matching: range)
        }

        func expectEvent(_ result: [String: Any], _ label: String, start: String, end: String, allDay: Bool) {
            let event = result["event"] as? [String: Any]
            print("\(label) 결과: ok=\(result["ok"] ?? "없음") start=\(event?["start"] ?? "없음") "
                  + "end=\(event?["end"] ?? "없음") all_day=\(event?["all_day"] ?? "없음")")
            check(result["ok"] as? Bool == true && event?["calendar"] as? String == name
                  && event?["start"] as? String == start && event?["end"] as? String == end
                  && event?["all_day"] as? Bool == allDay, label + " 결과의 시작·종료·종일·캘린더")
        }

        let oneDay: [String: Any] = ["title": "시험 종일 하루", "all_day": true,
                                     "start": "2027-01-05T00:00:00+09:00", "end": "2027-01-06T00:00:00+09:00"]
        let manyDays: [String: Any] = ["title": "시험 종일 여러 날", "all_day": true,
                                       "start": "2027-01-07T00:00:00+09:00", "end": "2027-01-10T00:00:00+09:00"]
        let timed: [String: Any] = ["title": "시험 시간 일정", "all_day": false,
                                    "start": "2027-01-12T10:00:00+09:00", "end": "2027-01-12T11:30:00+09:00"]
        let offMidnight: [String: Any] = ["title": "시험 자정 아님", "all_day": true,
                                          "start": "2027-01-14T00:00:00+09:00", "end": "2027-01-14T23:59:59+09:00"]

        let first = send([oneDay, manyDays, timed])
        expectEvent(first[0], "종일 하루", start: "2027-01-05T00:00:00.000+09:00",
                    end: "2027-01-06T00:00:00.000+09:00", allDay: true)
        expectEvent(first[1], "종일 여러 날", start: "2027-01-07T00:00:00.000+09:00",
                    end: "2027-01-10T00:00:00.000+09:00", allDay: true)
        expectEvent(first[2], "시간 일정", start: "2027-01-12T10:00:00.000+09:00",
                    end: "2027-01-12T11:30:00.000+09:00", allDay: false)
        var saved = events()
        for (title, allDay) in [("시험 종일 하루", true), ("시험 종일 여러 날", true), ("시험 시간 일정", false)] {
            let matches = saved.filter { $0.title == title }
            check(matches.count == 1 && matches[0].isAllDay == allDay,
                  "\(title) 저장 \(matches.count)개, isAllDay=\(matches.first.map { String($0.isAllDay) } ?? "없음")")
        }

        // 재시작 뒤 같은 요청이 다시 오는 경우(새 큐·새 저장소)와 한 번에 두 번 오는 경우.
        let again = send([oneDay, timed, manyDays, manyDays])
        expectEvent(again[0], "종일 하루 거듭", start: "2027-01-05T00:00:00.000+09:00",
                    end: "2027-01-06T00:00:00.000+09:00", allDay: true)
        expectEvent(again[1], "시간 일정 거듭", start: "2027-01-12T10:00:00.000+09:00",
                    end: "2027-01-12T11:30:00.000+09:00", allDay: false)
        expectEvent(again[3], "종일 여러 날 거듭", start: "2027-01-07T00:00:00.000+09:00",
                    end: "2027-01-10T00:00:00.000+09:00", allDay: true)
        saved = events()
        check(saved.count == 3, "같은 요청을 거듭 보낸 뒤 임시 캘린더 일정 \(saved.count)개(기대 3개)")

        let rejected = send([offMidnight])[0]
        print("자정 아닌 종일 결과: ok=\(rejected["ok"] ?? "없음") error=\(rejected["error"] ?? "없음")")
        check(rejected["ok"] as? Bool == false && rejected["error"] as? String == "bad_request",
              "자정이 아닌 종일 요청은 bad_request")
        saved = events()
        check(saved.count == 3 && !saved.contains { $0.title == "시험 자정 아님" },
              "거절한 요청은 저장하지 않음(일정 \(saved.count)개)")

        // 같은 요청을 거듭 보내면 처음 넣은 일정의 id를 그대로 돌려준다.
        check((first[2]["event"] as? [String: Any])?["recurring"] as? Bool == false, "반복 아닌 add 결과 recurring=false")
        let firstID = (first[0]["event"] as? [String: Any])?["id"] as? String
        let againID = (again[0]["event"] as? [String: Any])?["id"] as? String
        check(firstID?.isEmpty == false && firstID == againID, "같은 요청을 거듭 보내도 같은 id")

        // 수정·삭제: 이 시험이 넣은 일정의 id만 쓴다.
        let target: [String: Any] = ["title": "시험 수정 대상", "all_day": false,
                                     "start": "2027-01-20T10:00:00+09:00", "end": "2027-01-20T11:00:00+09:00"]
        let added = send([target])[0]
        expectEvent(added, "수정 대상 추가", start: "2027-01-20T10:00:00.000+09:00",
                    end: "2027-01-20T11:00:00.000+09:00", allDay: false)
        /// 새 저장소로 id의 일정을 찾아, 임시 캘린더 일정일 때만 read로 읽는다.
        /// 저장소가 해제되면 읽어 온 일정의 calendar가 nil이 되므로 읽는 동안 저장소를 붙잡는다.
        func temporaryEvent<T>(_ id: String, _ read: (EKEvent) -> T) -> T? {
            let reader = EKEventStore()
            return withExtendedLifetime(reader) {
                guard let event = reader.event(withIdentifier: id),
                      event.calendar?.calendarIdentifier == temporaryID else { return nil }
                return read(event)
            }
        }

        guard let eventID = (added["event"] as? [String: Any])?["id"] as? String, !eventID.isEmpty,
              temporaryEvent(eventID, { _ in true }) == true else {
            print("추가한 일정의 id가 임시 캘린더 일정이 아니어서 수정·삭제 전에 멈춥니다.")
            print("실제 저장 시험 실패 \(failures + 1)건")
            return false
        }

        let listed = send([["op": "list", "start": "2027-01-20T00:00:00+09:00",
                            "end": "2027-01-21T00:00:00+09:00"]])[0]
        let listedIDs = (listed["events"] as? [[String: Any]] ?? []).compactMap { $0["id"] as? String }
        check(listed["ok"] as? Bool == true && listedIDs.contains(eventID), "list 결과에 추가한 일정의 id")

        func stored(_ read: (EKEvent) -> Bool) -> Bool {
            temporaryEvent(eventID, read) == true
        }
        func update(_ fields: [String: Any]) -> [String: Any] {
            var request = fields
            request["op"] = "update"
            request["event_id"] = eventID
            return send([request])[0]
        }

        let retimed = update(["title": "시험 수정됨", "start": "2027-01-20T14:00:00+09:00",
                              "end": "2027-01-20T15:30:00+09:00"])
        expectEvent(retimed, "제목·시간 수정", start: "2027-01-20T14:00:00.000+09:00",
                    end: "2027-01-20T15:30:00.000+09:00", allDay: false)
        let retimedEvent = retimed["event"] as? [String: Any]
        check(retimedEvent?["id"] as? String == eventID && retimedEvent?["title"] as? String == "시험 수정됨"
              && stored { $0.title == "시험 수정됨" }, "제목 수정이 저장되고 id가 그대로")

        let toAllDay = update(["all_day": true, "start": "2027-01-21T00:00:00+09:00",
                               "end": "2027-01-22T00:00:00+09:00"])
        expectEvent(toAllDay, "종일로 전환", start: "2027-01-21T00:00:00.000+09:00",
                    end: "2027-01-22T00:00:00.000+09:00", allDay: true)
        check(stored { $0.isAllDay }, "종일 전환이 저장됨")

        let renamed = update(["title": "시험 종일 수정됨", "location": "회의실"])
        expectEvent(renamed, "종일 일정 제목만 수정", start: "2027-01-21T00:00:00.000+09:00",
                    end: "2027-01-22T00:00:00.000+09:00", allDay: true)
        check(stored { $0.title == "시험 종일 수정됨" && $0.location == "회의실" && $0.isAllDay },
              "제목·장소만 바꾸면 종일 시간은 그대로")

        let offMidnightStart = update(["start": "2027-01-21T09:00:00+09:00"])
        print("종일 일정 시작만 자정 아닌 값 결과: ok=\(offMidnightStart["ok"] ?? "없음") "
              + "error=\(offMidnightStart["error"] ?? "없음")")
        check(offMidnightStart["error"] as? String == "bad_request"
              && stored { $0.startDate == RelayTime.parse("2027-01-21T00:00:00+09:00") },
              "기존 종일 값과 합쳐 자정이 아니면 bad_request, 저장 안 함")

        let removed = send([["op": "delete", "event_id": eventID]])[0]
        let removedEvent = removed["deleted"] as? [String: Any]
        print("삭제 결과: ok=\(removed["ok"] ?? "없음") start=\(removedEvent?["start"] ?? "없음") "
              + "end=\(removedEvent?["end"] ?? "없음")")
        check(removed["ok"] as? Bool == true && removedEvent?["id"] as? String == eventID
              && removedEvent?["title"] as? String == "시험 종일 수정됨"
              && removedEvent?["start"] as? String == "2027-01-21T00:00:00.000+09:00"
              && removedEvent?["end"] as? String == "2027-01-22T00:00:00.000+09:00", "삭제 결과의 id·제목·시작·종료")
        check(relayStore.event(withIdentifier: eventID) == nil && EKEventStore().event(withIdentifier: eventID) == nil,
              "삭제한 일정이 남아 있지 않음")

        let missingUpdate = update(["title": "시험 없음"])
        let missingDelete = send([["op": "delete", "event_id": eventID]])[0]
        print("삭제 뒤 수정·삭제 결과: \(missingUpdate["error"] ?? "없음") \(missingDelete["error"] ?? "없음")")
        check(missingUpdate["error"] as? String == "not_found" && missingDelete["error"] as? String == "not_found",
              "삭제한 id로 수정·삭제하면 not_found")
        saved = events()
        check(saved.count == 3, "수정·삭제 뒤 임시 캘린더 일정 \(saved.count)개(기대 3개)")

        // 반복 일정: 임시 캘린더에 주 1회 3회 반복 일정을 EventKit으로 직접 만들고 회차를 골라 수정·삭제한다.
        guard let home = store.calendar(withIdentifier: temporaryID) else {
            print("임시 캘린더를 다시 찾지 못해 반복 시험 전에 멈춥니다.")
            print("실제 저장 시험 실패 \(failures + 1)건")
            return false
        }
        let series = EKEvent(eventStore: store)
        series.calendar = home
        series.title = "시험 반복"
        series.startDate = RelayTime.parse("2027-02-01T10:00:00+09:00")!
        series.endDate = RelayTime.parse("2027-02-01T11:00:00+09:00")!
        series.timeZone = RelayTime.zone
        series.addRecurrenceRule(EKRecurrenceRule(
            recurrenceWith: .weekly, interval: 1, end: EKRecurrenceEnd(occurrenceCount: 3)))
        do {
            try store.save(series, span: .futureEvents, commit: true)
        } catch {
            print("반복 일정을 만들지 못해 멈춥니다.")
            print("실제 저장 시험 실패 \(failures + 1)건")
            return false
        }
        seriesID = series.eventIdentifier
        guard let seriesID, !seriesID.isEmpty,
              temporaryEvent(seriesID, { _ in true }) == true else {
            print("반복 일정의 id가 임시 캘린더 일정이 아니어서 수정·삭제 전에 멈춥니다.")
            print("실제 저장 시험 실패 \(failures + 1)건")
            return false
        }

        /// 임시 캘린더 안의 시험 반복 회차(제목, 시작)를 시작 순으로.
        func seriesOccurrences() -> [String] {
            let reader = EKEventStore()
            guard let calendar = reader.calendar(withIdentifier: temporaryID) else { return [] }
            let range = reader.predicateForEvents(
                withStart: RelayTime.parse("2027-02-01T00:00:00+09:00")!,
                end: RelayTime.parse("2027-02-16T00:00:00+09:00")!, calendars: [calendar])
            return reader.events(matching: range).filter { ($0.title ?? "").hasPrefix("시험 반복") }
                .sorted { $0.startDate < $1.startDate }
                .map { ($0.title ?? "") + " " + RelayTime.format($0.startDate) }
        }
        func changeSeries(_ op: String, _ fields: [String: Any]) -> [String: Any] {
            var request = fields
            request["op"] = op
            request["event_id"] = seriesID
            return send([request])[0]
        }

        let seriesList = send([["op": "list", "start": "2027-02-01T00:00:00+09:00",
                                "end": "2027-02-16T00:00:00+09:00"]])[0]
        let listedSeries = (seriesList["events"] as? [[String: Any]] ?? []).filter { $0["id"] as? String == seriesID }
        check(listedSeries.count == 3 && listedSeries.allSatisfy { $0["recurring"] as? Bool == true }
              && listedSeries.compactMap { $0["start"] as? String } == [
                "2027-02-01T10:00:00.000+09:00", "2027-02-08T10:00:00.000+09:00", "2027-02-15T10:00:00.000+09:00"],
              "list 결과에 반복 회차 3개, 같은 id, recurring=true (\(listedSeries.count)개)")

        let noOccurrence = changeSeries("update", ["title": "시험 반복 회차 없음"])
        print("회차 없이 반복 일정 수정 결과: \(noOccurrence["error"] ?? "없음") \(noOccurrence["detail"] ?? "없음")")
        check(noOccurrence["error"] as? String == "bad_request"
              && noOccurrence["detail"] as? String == "반복 일정은 바꿀 회차의 시작 시각이 필요합니다.",
              "회차 없이 반복 일정을 수정하면 bad_request")

        let wrongOccurrence = changeSeries("delete", ["occurrence_start": "2027-02-01T10:30:00.000+09:00"])
        check(wrongOccurrence["error"] as? String == "not_found", "없는 회차 시각이면 not_found")

        let secondChanged = changeSeries("update", [
            "occurrence_start": "2027-02-08T10:00:00.000+09:00", "title": "시험 반복 둘째 수정",
            "start": "2027-02-08T13:00:00+09:00", "end": "2027-02-08T14:00:00+09:00"])
        expectEvent(secondChanged, "둘째 회차 수정", start: "2027-02-08T13:00:00.000+09:00",
                    end: "2027-02-08T14:00:00.000+09:00", allDay: false)
        var occurrencesNow = seriesOccurrences()
        print("둘째 회차 수정 뒤: \(occurrencesNow)")
        check(occurrencesNow == ["시험 반복 2027-02-01T10:00:00.000+09:00",
                                 "시험 반복 둘째 수정 2027-02-08T13:00:00.000+09:00",
                                 "시험 반복 2027-02-15T10:00:00.000+09:00"], "둘째 회차만 바뀌고 첫째·셋째 그대로")

        let thirdRemoved = changeSeries("delete", ["occurrence_start": "2027-02-15T10:00:00.000+09:00"])
        let thirdEvent = thirdRemoved["deleted"] as? [String: Any]
        check(thirdRemoved["ok"] as? Bool == true && thirdEvent?["start"] as? String == "2027-02-15T10:00:00.000+09:00",
              "셋째 회차 삭제 결과")
        occurrencesNow = seriesOccurrences()
        print("셋째 회차 삭제 뒤: \(occurrencesNow)")
        check(occurrencesNow == ["시험 반복 2027-02-01T10:00:00.000+09:00",
                                 "시험 반복 둘째 수정 2027-02-08T13:00:00.000+09:00"], "셋째만 지워지고 2회차 남음")
        let thirdAgain = changeSeries("delete", ["occurrence_start": "2027-02-15T10:00:00.000+09:00"])
        check(thirdAgain["error"] as? String == "not_found", "지운 회차를 다시 지우면 not_found")

        print(failures == 0 ? "실제 저장 시험 통과" : "실제 저장 시험 실패 \(failures)건")
        return failures == 0
    }
}
