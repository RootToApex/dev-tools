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
                var fields = listedFields(event)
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
                return .event(listedFields(same))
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
                return .event(listedFields(event))
            } catch {
                return .failure(hasFullAccess ? .internalError : .noPermission)
            }
        case .update(let eventID, let occurrence, let changes):
            let event: EKEvent
            switch writableEvent(eventID, occurrence) {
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
        case .delete(let eventID, let occurrence):
            let event: EKEvent
            switch writableEvent(eventID, occurrence) {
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
    /// event(withIdentifier:)는 반복 일정의 첫 회차를 주므로, 반복 일정은 occurrence_start의 회차를 다시 찾는다.
    private func writableEvent(_ eventID: String, _ occurrence: Date?) -> Result<EKEvent, RelayError> {
        guard let found = store.event(withIdentifier: eventID) else { return .failure(.notFound) }
        guard let calendar = found.calendar, calendar.allowsContentModifications else {
            return .failure(.calendarReadonly)
        }
        guard isRecurring(found) else { return .success(found) }
        guard let occurrence else { return .failure(.occurrenceRequired) }
        let around = store.predicateForEvents(withStart: occurrence.addingTimeInterval(-86_400),
                                              end: occurrence.addingTimeInterval(86_400), calendars: [calendar])
        guard let event = store.events(matching: around).first(where: {
            $0.eventIdentifier == eventID
                && RelayTime.isOccurrence(start: $0.startDate, allDay: $0.isAllDay, at: occurrence)
        }) else { return .failure(.notFound) }
        return .success(event)
    }

    /// 회차를 따로 고친 반복 일정(분리된 회차)도 반복 일정으로 본다.
    private func isRecurring(_ event: EKEvent) -> Bool {
        event.hasRecurrenceRules || event.isDetached
    }

    /// list·add 결과: 일정 칸에 반복 여부를 더한다.
    private func listedFields(_ event: EKEvent) -> [String: Any] {
        var fields = eventFields(event)
        fields["recurring"] = isRecurring(event)
        return fields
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
