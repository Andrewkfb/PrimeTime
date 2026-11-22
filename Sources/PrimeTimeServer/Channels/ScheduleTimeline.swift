import Foundation
import Hummingbird

/// Admin-only, read-only forecast. No stream URLs, credentials or cursor internals are returned.
struct ScheduleTimeline: ResponseCodable, Sendable {
    struct Block: Codable, Sendable {
        var start: Date
        var end: Date
        var title: String
        var subtitle: String?
        var kind: String
        var itemID: Int
        var mediaKind: String
        var seriesTitle: String?
        var templateID: String?
        var slotID: String?
        var trimmed: Bool
        var loop: Bool
        var preserved: Bool
    }
    struct Slot: Codable, Sendable {
        var id: String
        var templateID: String
        var number: Int
        var plannedStart: Date?
        var actualStart: Date?
    }
    var date: String
    var timeZone: String
    var dayStart: Date
    var dayEnd: Date
    var coveredFrom: Date
    var coveredThrough: Date
    var truncated: Bool
    var historical: Bool
    var blocks: [Block]
    var slots: [Slot]
}

extension PlayoutService {
    func timeline(_ request: PreviewRequest) throws -> ScheduleTimeline {
        let selected: Date
        if let key = request.date, !key.isEmpty {
            guard ChannelProgramming.validDate(key) else {
                throw ChannelValidationError(description: "Preview dates use YYYY-MM-DD.")
            }
            let formatter = DateFormatter()
            formatter.calendar = calendar; formatter.timeZone = calendar.timeZone
            formatter.locale = Locale(identifier: "en_US_POSIX"); formatter.dateFormat = "yyyy-MM-dd"
            guard let parsed = formatter.date(from: key), formatter.string(from: parsed) == key else {
                throw ChannelValidationError(description: "Preview dates use YYYY-MM-DD.")
            }
            selected = parsed
        } else { selected = now() }
        let start = calendar.startOfDay(for: selected)
        guard let end = calendar.date(byAdding: .day, value: 1, to: start) else {
            throw ChannelValidationError(description: "Choose a valid preview date.")
        }
        var programming = request.programming ?? ChannelProgramming()
        try programming.validate(entries: request.entries, simpleOrder: request.orderMode)
        // Fetch one extra so a dense day is explicitly marked incomplete rather than drawn as off air.
        let limit = 2000
        let today = calendar.startOfDay(for: now())
        let preview = try preview(channelID: request.id, mode: request.orderMode, entries: request.entries,
                                  follow: request.followCollectionOrder ?? true, programming: programming,
                                  date: start == today && request.id == nil ? nil : start, count: limit + 1)
            .filter { Double($0.start) < end.timeIntervalSince1970 && Double($0.end) > start.timeIntervalSince1970 }
        let drafts = Array(preview.prefix(limit))
        let airings = try GuideQueries(db: db, provider: nil).previewAirings(drafts, channelID: request.id ?? 0)
        let blocks = zip(drafts, airings).map { draft, airing in
            ScheduleTimeline.Block(start: airing.start, end: airing.end, title: airing.title,
                subtitle: airing.subtitle, kind: draft.airingKind, itemID: airing.itemID,
                mediaKind: airing.kind, seriesTitle: airing.seriesTitle, templateID: draft.sourceTemplateID,
                slotID: draft.sourceSlotID, trimmed: draft.outPoint != nil && !draft.loop,
                loop: draft.loop, preserved: draft.preservedInPreview)
        }
        let template = programming.mode == .programmed ? programming.template(on: start, calendar: calendar) : nil
        let slots: [ScheduleTimeline.Slot] = template?.slots.enumerated().map { index, slot in
            let planned = programming.shuffleSlots ? nil : slot.startMinute.flatMap { minute in
                calendar.date(bySettingHour: minute / 60, minute: minute % 60, second: 0, of: start,
                              matchingPolicy: .nextTime, repeatedTimePolicy: .first, direction: .forward)
            }
            let first = drafts.first { $0.sourceTemplateID == template?.id && $0.sourceSlotID == slot.id }
            return ScheduleTimeline.Slot(id: slot.id, templateID: template!.id, number: index + 1,
                plannedStart: planned, actualStart: first.map { Date(timeIntervalSince1970: Double($0.start)) })
        } ?? []
        let first = drafts.first.map { Date(timeIntervalSince1970: Double($0.start)) } ?? end
        let last = drafts.last.map { Date(timeIntervalSince1970: Double($0.end)) } ?? first
        return ScheduleTimeline(date: ChannelProgramming.dateKey(start, calendar: calendar), timeZone: calendar.timeZone.identifier,
            dayStart: start, dayEnd: end, coveredFrom: max(start, first), coveredThrough: min(end, last),
            truncated: preview.count > limit, historical: start < calendar.startOfDay(for: now()), blocks: blocks, slots: slots)
    }
}

func addScheduleTimelineRoute(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    api.post("channels/timeline") { request, context -> ScheduleTimeline in
        let body = try await request.decode(as: PreviewRequest.self, context: context)
        do { return try await services.playout.timeline(body) }
        catch { throw channelError(error) }
    }
}
