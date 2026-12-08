import Foundation

enum RelayTime {
    static let zone = TimeZone(identifier: "Asia/Seoul")!
    private static let seconds: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.timeZone = zone
        return formatter
    }()
    private static let fractional: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.timeZone = zone
        formatter.formatOptions.insert(.withFractionalSeconds)
        return formatter
    }()

    static func parse(_ value: String) -> Date? {
        guard value.range(
            of: #"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?\+09:00\z"#,
            options: .regularExpression
        ) != nil else { return nil }

        let whole = String(value.prefix(19)) + "+09:00"
        guard let date = seconds.date(from: whole), seconds.string(from: date) == whole else {
            return nil
        }
        let fraction = value.dropFirst(19).dropLast(6)
        return date.addingTimeInterval(Double("0" + fraction) ?? 0)
    }

    static func format(_ date: Date) -> String {
        fractional.string(from: date)
    }

    /// EventKit은 종일 일정의 종료를 마지막 날 23:59:59로 준다. 계약대로 다음 날 자정(포함 안 함)으로 바꾼다.
    static func allDayEnd(_ end: Date) -> Date {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let lastDay = calendar.startOfDay(for: end.addingTimeInterval(-1))
        return calendar.date(byAdding: .day, value: 1, to: lastDay)!
    }

    static func isMidnight(_ date: Date) -> Bool {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        return calendar.startOfDay(for: date) == date
    }

    /// 반복 일정의 회차가 요청의 occurrence_start와 같은지. 종일 회차는 그날 KST 자정과 비교한다.
    static func isOccurrence(start: Date, allDay: Bool, at occurrence: Date) -> Bool {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let own = allDay ? calendar.startOfDay(for: start) : start
        return abs(own.timeIntervalSince(occurrence)) < 0.001
    }
}

/// 같은 일정인지 가리는 값. 종일 일정의 종료는 EventKit의 23:59:59를 다음 날 자정으로 맞춰 비교한다.
struct EventKey: Equatable {
    let title: String
    let start: Date
    let end: Date
    let allDay: Bool

    init(title: String, start: Date, end: Date, allDay: Bool) {
        self.title = title
        self.start = start
        self.end = allDay ? RelayTime.allDayEnd(end) : end
        self.allDay = allDay
    }
}

/// update 요청에서 바꿀 칸. nil이면 그대로 둔다. location·notes는 .some(nil)이면 지운다.
struct EventChanges {
    var title: String?
    var start: Date?
    var end: Date?
    var allDay: Bool?
    var location: String??
    var notes: String??

    var isEmpty: Bool {
        title == nil && !changesTime && location == nil && notes == nil
    }

    var changesTime: Bool {
        start != nil || end != nil || allDay != nil
    }

    static func validTitle(_ title: String) -> Bool {
        (1...200).contains(title.count)
    }

    /// 종료가 시작보다 뒤이고, 종일이면 시작·종료가 KST 자정이다.
    static func validTime(start: Date, end: Date, allDay: Bool) -> Bool {
        start < end && (!allDay || (RelayTime.isMidnight(start) && RelayTime.isMidnight(end)))
    }

    /// 바꿀 칸을 기존 일정 값에 합친 뒤 add와 같은 규칙으로 검사한다. 받은 제목과 바뀐 시간만 검사한다.
    func merged(onto current: EventKey) throws -> EventKey {
        if let title, !Self.validTitle(title) { throw RelayError.badRequest }
        let start = self.start ?? current.start
        let end = self.end ?? current.end
        let allDay = self.allDay ?? current.allDay
        if changesTime, !Self.validTime(start: start, end: end, allDay: allDay) {
            throw RelayError.badRequest
        }
        return EventKey(title: title ?? current.title, start: start, end: end, allDay: allDay)
    }
}

struct RelayRequest: Decodable {
    enum Operation {
        case calendars
        case list(start: Date, end: Date)
        case add(title: String, start: Date, end: Date, allDay: Bool,
                 calendar: String?, location: String?, notes: String?)
        case update(eventID: String, occurrence: Date?, changes: EventChanges)
        case delete(eventID: String, occurrence: Date?)
    }

    private enum Key: String, CodingKey {
        case v, id, op, start, end, title, calendar, location, notes
        case createdAt = "created_at"
        case allDay = "all_day"
        case eventID = "event_id"
        case occurrenceStart = "occurrence_start"
    }

    private enum Name: String, Decodable {
        case calendars, list, add, update, delete
    }

    let id: String?
    let createdAt: Date?
    let operation: Result<Operation, RelayError>

    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: Key.self)
        let candidate = try? fields.decode(String.self, forKey: .id)
        id = candidate.flatMap { value in
            guard !value.isEmpty, value != ".", value != "..", !value.contains("/"),
                  !value.utf8.contains(0), value.utf8.count <= 250 else { return nil }
            return value
        }
        createdAt = try? fields.decode(Date.self, forKey: .createdAt)

        do {
            guard let id,
                  id.range(of: #"\A[0-9a-fA-F]{12}4[0-9a-fA-F]{3}[89aAbB][0-9a-fA-F]{15}\z"#,
                           options: .regularExpression) != nil,
                  createdAt != nil, try fields.decode(Int.self, forKey: .v) == 1 else {
                throw RelayError.badRequest
            }
            let name = try fields.decode(Name.self, forKey: .op)
            switch name {
            case .calendars:
                operation = .success(.calendars)
                return
            case .update, .delete:
                let eventID = try fields.decode(String.self, forKey: .eventID)
                guard (1...512).contains(eventID.count) else { throw RelayError.badRequest }
                // 빠진 칸은 그대로 두고, 들어온 칸은 null이면 안 되는 형식(location·notes만 null 허용)으로 읽는다.
                func given<T: Decodable>(_ type: T.Type, _ key: Key) throws -> T? {
                    fields.contains(key) ? try fields.decode(type, forKey: key) : nil
                }
                let occurrence = try given(Date.self, .occurrenceStart)
                guard name == .update else {
                    operation = .success(.delete(eventID: eventID, occurrence: occurrence))
                    return
                }
                let changes = EventChanges(
                    title: try given(String.self, .title),
                    start: try given(Date.self, .start),
                    end: try given(Date.self, .end),
                    allDay: try given(Bool.self, .allDay),
                    location: try given(String?.self, .location),
                    notes: try given(String?.self, .notes)
                )
                guard !changes.isEmpty else { throw RelayError.badRequest }
                operation = .success(.update(eventID: eventID, occurrence: occurrence, changes: changes))
                return
            case .list, .add:
                break
            }

            let start = try fields.decode(Date.self, forKey: .start)
            let end = try fields.decode(Date.self, forKey: .end)
            guard start < end else { throw RelayError.badRequest }
            if name == .list {
                operation = .success(.list(start: start, end: end))
                return
            }

            let title = try fields.decode(String.self, forKey: .title)
            let allDay = try fields.decode(Bool.self, forKey: .allDay)
            guard EventChanges.validTitle(title),
                  EventChanges.validTime(start: start, end: end, allDay: allDay) else {
                throw RelayError.badRequest
            }
            operation = .success(.add(
                title: title, start: start, end: end, allDay: allDay,
                calendar: try fields.decode(String?.self, forKey: .calendar),
                location: try fields.decode(String?.self, forKey: .location),
                notes: try fields.decode(String?.self, forKey: .notes)
            ))
        } catch {
            operation = .failure(error as? RelayError ?? .badRequest)
        }
    }
}

enum RelayError: Error {
    case noPermission
    case badRequest
    /// 반복 일정인데 occurrence_start가 없다. 코드는 bad_request, 설명만 다르다.
    case occurrenceRequired
    case calendarNotFound
    case calendarReadonly
    case notFound
    case tooWide
    case internalError

    var code: String {
        switch self {
        case .noPermission: return "no_permission"
        case .badRequest, .occurrenceRequired: return "bad_request"
        case .calendarNotFound: return "calendar_not_found"
        case .calendarReadonly: return "calendar_readonly"
        case .notFound: return "not_found"
        case .tooWide: return "too_wide"
        case .internalError: return "internal"
        }
    }

    var detail: String {
        switch self {
        case .noPermission: return "캘린더 전체 접근 권한이 없습니다."
        case .badRequest: return "요청의 필수 항목이 없거나 형식이 올바르지 않습니다."
        case .occurrenceRequired: return "반복 일정은 바꿀 회차의 시작 시각이 필요합니다."
        case .calendarNotFound: return "지정한 캘린더를 찾을 수 없습니다."
        case .calendarReadonly: return "읽기 전용 캘린더라 일정을 추가·수정·삭제할 수 없습니다."
        case .notFound: return "지정한 일정을 찾을 수 없습니다."
        case .tooWide: return "조회 기간은 최대 31일입니다."
        case .internalError: return "캘린더 요청을 처리하지 못했습니다."
        }
    }
}

enum RelayReply {
    case calendars([[String: Any]])
    case events([[String: Any]])
    case event([String: Any])
    case deleted([String: Any])
    case failure(RelayError)

    var logMessage: String {
        if case .failure(let error) = self { return "요청 실패 " + error.code }
        return "요청 성공"
    }

    func json(id: String) throws -> Data {
        var fields: [String: Any] = ["v": 1, "id": id, "ok": true]
        switch self {
        case .calendars(let calendars):
            fields["calendars"] = calendars
        case .events(let events):
            fields["events"] = events
        case .event(let event):
            fields["event"] = event
        case .deleted(let event):
            fields["deleted"] = event
        case .failure(let error):
            fields["ok"] = false
            fields["error"] = error.code
            fields["detail"] = error.detail
        }
        return try JSONSerialization.data(withJSONObject: fields)
    }
}
