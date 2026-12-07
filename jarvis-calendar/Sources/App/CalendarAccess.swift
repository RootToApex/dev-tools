import EventKit
import Foundation

@available(macOS 14.0, *)
final class CalendarAccess {
    private let store = EKEventStore()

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
        }
    }

    private func eventFields(_ event: EKEvent) -> [String: Any] {
        [
            "title": event.title ?? "",
            "start": RelayTime.format(event.startDate),
            "end": RelayTime.format(event.isAllDay ? RelayTime.allDayEnd(event.endDate) : event.endDate),
            "all_day": event.isAllDay,
            "calendar": event.calendar.title
        ]
    }
}
