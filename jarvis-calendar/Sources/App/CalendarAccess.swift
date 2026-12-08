import EventKit
import Foundation

@available(macOS 14.0, *)
final class CalendarAccess {
    private let store: EKEventStore

    init(store: EKEventStore = EKEventStore()) {
        self.store = store
    }

    var hasFullAccess: Bool {
        EKEventStore.authorizationStatus(for: .event) == .fullAccess
    }

    func requestPermission() {
        let status = EKEventStore.authorizationStatus(for: .event)
        if status == .notDetermined || status == .writeOnly {
            store.requestFullAccessToEvents { _, _ in }
        }
    }

    func handle(_ operation: RelayRequest.Operation) -> RelayReply {
        switch operation {
        case .calendars:
            let defaultID = store.defaultCalendarForNewEvents?.calendarIdentifier
            return .calendars(store.calendars(for: .event).map { calendar in
                [
                    "title": calendar.title,
                    "writable": calendar.allowsContentModifications,
                    "is_default": calendar.calendarIdentifier == defaultID
                ]
            })
        case .list(let start, let end):
            let predicate = store.predicateForEvents(withStart: start, end: end, calendars: nil)
            return .events(store.events(matching: predicate).sorted {
                $0.startDate < $1.startDate
            }.map { event in
                var fields = eventFields(event)
                fields["location"] = event.location.map { $0 as Any } ?? NSNull()
                return fields
            })
        case .add(let title, let start, let end, let allDay, let name, let location, let notes):
            let defaultCalendar = store.defaultCalendarForNewEvents
            let calendar: EKCalendar?
            if let name, name != defaultCalendar?.title {
                let matches = store.calendars(for: .event).filter { $0.title == name }
                calendar = matches.first(where: { $0.allowsContentModifications }) ?? matches.first
            } else {
                calendar = defaultCalendar
            }
            guard let calendar else { return .failure(.calendarNotFound) }
            guard calendar.allowsContentModifications else { return .failure(.calendarReadonly) }

            // 저장 뒤 결과를 쓰기 전에 재시작돼 같은 요청이 다시 와도 일정이 늘지 않게, 같은 일정이 있으면 그것을 돌려준다.
            let wanted = EventKey(title: title, start: start, end: end, allDay: allDay)
            let nearby = store.predicateForEvents(withStart: start, end: end, calendars: [calendar])
            if let same = store.events(matching: nearby).first(where: {
                EventKey(title: $0.title ?? "", start: $0.startDate, end: $0.endDate, allDay: $0.isAllDay) == wanted
            }) {
                return .event(eventFields(same))
            }

            let event = EKEvent(eventStore: store)
            event.calendar = calendar
            event.title = title
            event.startDate = start
            event.endDate = end
            // 종일 일정에 시간대를 지정하면 EventKit이 종일 표시를 푼다.
            event.timeZone = allDay ? nil : RelayTime.zone
            event.isAllDay = allDay
            event.location = location
            event.notes = notes
            do {
                try store.save(event, span: .thisEvent)
                return .event(eventFields(event))
            } catch {
                return .failure(hasFullAccess ? .internalError : .noPermission)
            }
        case .update(let eventID, let changes):
            let event: EKEvent
            switch writableEvent(eventID) {
            case .success(let found): event = found
            case .failure(let error): return .failure(error)
            }
            let current = EventKey(title: event.title ?? "", start: event.startDate,
                                   end: event.endDate, allDay: event.isAllDay)
            guard let wanted = try? changes.merged(onto: current) else { return .failure(.badRequest) }
            if changes.title != nil {
                event.title = wanted.title
            }
            if changes.changesTime {
                event.startDate = wanted.start
                event.endDate = wanted.end
                // 종일 일정에 시간대를 지정하면 EventKit이 종일 표시를 푼다.
                event.timeZone = wanted.allDay ? nil : RelayTime.zone
                event.isAllDay = wanted.allDay
            }
            if let location = changes.location {
                event.location = location
            }
            if let notes = changes.notes {
                event.notes = notes
            }
            do {
                // 반복 일정은 이 한 번만 바꾼다.
                try store.save(event, span: .thisEvent)
                return .event(eventFields(event))
            } catch {
                return .failure(hasFullAccess ? .internalError : .noPermission)
            }
        case .delete(let eventID):
            let event: EKEvent
            switch writableEvent(eventID) {
            case .success(let found): event = found
            case .failure(let error): return .failure(error)
            }
            let deleted = eventFields(event).filter { ["id", "title", "start", "end"].contains($0.key) }
            do {
                // 반복 일정은 이 한 번만 지운다.
                try store.remove(event, span: .thisEvent)
                return .deleted(deleted)
            } catch {
                return .failure(hasFullAccess ? .internalError : .noPermission)
            }
        }
    }

    /// id로 일정을 찾는다. 없으면 not_found, 읽기 전용 캘린더의 일정이면 calendar_readonly.
    private func writableEvent(_ eventID: String) -> Result<EKEvent, RelayError> {
        guard let event = store.event(withIdentifier: eventID) else { return .failure(.notFound) }
        guard event.calendar?.allowsContentModifications == true else { return .failure(.calendarReadonly) }
        return .success(event)
    }

    private func eventFields(_ event: EKEvent) -> [String: Any] {
        [
            "id": event.eventIdentifier ?? "",
            "title": event.title ?? "",
            "start": RelayTime.format(event.startDate),
            "end": RelayTime.format(event.isAllDay ? RelayTime.allDayEnd(event.endDate) : event.endDate),
            "all_day": event.isAllDay,
            "calendar": event.calendar.title
        ]
    }
}
