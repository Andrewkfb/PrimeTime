import Foundation
import PrimeTimeCore

/// Resolved sources keep database access out of the scheduling loop. Every random choice is seeded.
struct ScheduleEngine {
    var channelID: Int
    var config: ChannelProgramming
    var simpleOrder: OrderMode
    var programs: [ProgramCandidate]
    var sources: [String: [ProgramCandidate]]
    var folders: [String: [ProgramCandidate]]
    var fallback: ProgramCandidate?
    var calendar: Calendar
    /// Some content uses a removed Watched filter or Date Watched sort with no saved result: keep the committed airings.
    var needsRepair = false

    struct State: Codable {
        var positions: [String: Int] = [:]
        var rotations: [String: Int] = [:]
        var lastItem: Int?
        var lastIndex = 0
        var lastDay: String?
        var activeSlot: String?
        var activeDay: String?
        var consumed = 0
        var slotBegan = 0
        var activeGroup: String?
        var completed: [String: String] = [:]
        /// Keep one rebuild's random starting point stable across incremental day forecasts.
        var randomSeedStart: Int?
        /// Finish the current program and its break before applying an edit.
        var commitThrough = 0
    }

    static func load(channelID: Int, draft: ChannelDraft, db: Database, calendar: Calendar,
                     context: ExpansionContext? = nil) throws -> ScheduleEngine {
        let context = context ?? ExpansionContext(db: db)
        let unrepairedBefore = context.unrepaired
        let all = try ProgramList.expand(draft.entries, db: db, followCollectionOrder: draft.followCollectionOrder, context: context)
        var sources: [String: [ProgramCandidate]] = [:]
        for template in draft.programming.allTemplates {
            for slot in template.slots {
                let items = try slot.entry.map { try ProgramList.expand([$0], db: db, followCollectionOrder: draft.followCollectionOrder, context: context) } ?? all
                sources[template.id + "/" + slot.id] = items.filter { slot.season == nil || $0.season == slot.season }
            }
        }
        let paths = Set(([draft.programming.filler.folder] + draft.programming.allTemplates.flatMap { $0.slots.map(\.fillerFolder) }).compactMap { $0 })
        let rows = paths.isEmpty && draft.programming.filler.fallbackItemID == nil ? [] : try context.playableRows()
        var folders: [String: [ProgramCandidate]] = [:]
        for path in paths {
            folders[path] = rows.filter { ($0.string("path") ?? "").hasPrefix(path + (path.hasSuffix("/") ? "" : "/")) }
                .compactMap(ProgramList.candidate)
        }
        let fallback = rows.first { $0.int("id") == draft.programming.filler.fallbackItemID }.flatMap(ProgramList.candidate)
        return ScheduleEngine(channelID: channelID, config: draft.programming, simpleOrder: draft.orderMode,
                              programs: all, sources: sources, folders: folders, fallback: fallback, calendar: calendar,
                              needsRepair: context.unrepaired > unrepairedBefore)
    }

    var fingerprint: String {
        let encoder = JSONEncoder(); encoder.outputFormatting = .sortedKeys
        let settings = String(decoding: (try? encoder.encode(config)) ?? Data(), as: UTF8.self)
        func keys(_ items: [ProgramCandidate]) -> String { items.map { "\($0.itemID):\($0.duration):\($0.showKey):\($0.season ?? -1):\($0.episode ?? -1):\($0.release):\($0.partKey ?? ""):\($0.partNumber ?? -1):\($0.block ?? "")" }.joined(separator: ",") }
        return String(stableHash(settings + simpleOrder.rawValue + keys(programs)
            + sources.keys.sorted().map { $0 + keys(sources[$0]!) }.joined()
            + folders.keys.sorted().map { $0 + keys(folders[$0]!) }.joined() + (fallback.map { keys([$0]) } ?? "")), radix: 16)
    }

    func day(_ time: Int) -> String { scheduleDay(time, calendar: calendar) }

    func build(from start: Int, until: Int, resume: AiringDraft?, resetStart: Bool = false) -> [AiringDraft] {
        guard start < until else { return [] }
        var state = resume?.cursor.flatMap { try? JSONDecoder().decode(State.self, from: Data($0.utf8)) } ?? State()
        if state.lastItem == nil, let resume, resume.airingKind == "program" {
            state.lastItem = resume.itemID; state.lastIndex = resume.seqIndex; state.lastDay = resume.seqDay
        }
        if resetStart && config.randomStart { state = State() }
        var output: [AiringDraft] = []
        var time = start
        var sourceTemplateID: String?
        var sourceSlotID: String?

        func stamp(_ from: Int, commit: Int) {
            state.commitThrough = commit
            let encoder = JSONEncoder(); encoder.outputFormatting = .sortedKeys
            let text = String(decoding: (try? encoder.encode(state)) ?? Data(), as: UTF8.self)
            for index in from..<output.count { output[index].cursor = text }
        }
        func append(_ item: ProgramCandidate?, duration: Int, kind: String, group: String?, title: String? = nil,
                    hidden: Bool = false, trim: Bool = false, loop: Bool = false) {
            guard duration > 0 else { return }
            var airing = AiringDraft(start: time, end: time + duration, itemID: item?.itemID ?? 0,
                                     seqIndex: state.lastIndex, seqDay: state.lastDay)
            airing.airingKind = kind; airing.guideGroup = group; airing.guideTitle = title; airing.guideHidden = hidden
            airing.outPoint = (trim || loop) ? Double(loop ? item?.duration ?? duration : duration) : nil
            airing.loop = loop
            airing.sourceTemplateID = sourceTemplateID
            airing.sourceSlotID = sourceSlotID
            output.append(airing); time += duration
        }
        func gap(to end: Int, filler: Bool, folder: String?, group: String?, title: String? = nil) {
            guard end > time else { return }
            let begin = output.count
            let list = folder.flatMap { folders[$0] } ?? []
            var attempts = 0
            while filler, !list.isEmpty, time < end {
                let key = "filler:" + (folder ?? "")
                let cursor = state.positions[key, default: 0]
                let ordered = config.filler.order == .shuffle ? seededShuffle(list, seed: dailySeed(channelID: channelID, day: day(time)) ^ UInt64(cursor / list.count)) : list
                let item = ordered[cursor % list.count]
                state.positions[key] = cursor + 1
                let remaining = end - time
                if item.duration <= remaining || config.filler.trim {
                    append(item, duration: min(item.duration, remaining), kind: "filler", group: group, title: title, hidden: true, trim: item.duration > remaining)
                    attempts = 0
                } else { attempts += 1; if attempts >= list.count { break } }
            }
            if time < end {
                if filler, let fallback {
                    append(fallback, duration: end - time, kind: "fallback", group: group, title: title, hidden: true, loop: true)
                } else { append(nil, duration: end - time, kind: "offAir", group: group, title: title, hidden: group != nil) }
            }
            stamp(begin, commit: time)
        }
        func breakClips(folder: String?, limit: Int, group: String, title: String?) {
            guard let folder, time < limit else { return }
            let begin = output.count
            let list = folders[folder] ?? []
            if config.filler.amount == .minutes {
                gap(to: min(limit, time + config.filler.minutes * 60), filler: true, folder: folder, group: group, title: title)
            } else if !list.isEmpty {
                for _ in 0..<config.filler.clips where time < limit {
                    let key = "filler:" + folder
                    let cursor = state.positions[key, default: 0]
                    let ordered = config.filler.order == .shuffle ? seededShuffle(list, seed: dailySeed(channelID: channelID, day: day(time)) ^ UInt64(cursor / list.count)) : list
                    let item = ordered[cursor % list.count]
                    state.positions[key] = cursor + 1
                    if item.duration > limit - time && !config.filler.trim { break }
                    append(item, duration: min(item.duration, limit - time), kind: "filler", group: group, title: title, hidden: true, trim: item.duration > limit - time)
                }
            } else if let fallback {
                append(fallback, duration: min(limit - time, fallback.duration * config.filler.clips), kind: "fallback", group: group, title: title, hidden: true, loop: true)
            }
            stamp(begin, commit: time)
        }
        func padding(folder: String?, limit: Int, group: String, title: String?) {
            let minutes: Int
            switch config.filler.padding { case .off: return; case .halfHour: minutes = 30; case .hour: minutes = 60; case .quarterHour: minutes = 15 }
            let date = Date(timeIntervalSince1970: Double(time))
            let components = calendar.dateComponents([.minute, .second], from: date)
            let seconds = (components.minute! % minutes) * 60 + components.second!
            if seconds > 0 { gap(to: min(limit, time + minutes * 60 - seconds), filler: true, folder: folder, group: group, title: title) }
        }
        func emit(_ unit: [ProgramCandidate], limit: Int?, slot: ProgramSlot?, key: String) {
            let begin = output.count
            let group = slot?.guide == .block ? key + ":" + day(time) : "program:\(channelID):\(time)"
            let title = slot?.guide == .block ? slot?.title : nil
            let folder: String? = slot?.filler == ProgramSlot.Filler.none ? nil : slot?.filler == .folder ? slot?.fillerFolder : config.filler.folder
            let hardEnd = limit ?? Int.max / 2
            let unitDuration = unit.reduce(0) { $0 + $1.duration }
            if config.filler.placement != .after {
                breakClips(folder: folder, limit: max(time, hardEnd - unitDuration), group: group, title: title)
                if slot?.filler != ProgramSlot.Filler.none { padding(folder: folder, limit: max(time, hardEnd - unitDuration), group: group, title: title) }
            }
            for item in unit where time < hardEnd {
                let duration = min(item.duration, hardEnd - time)
                state.lastItem = item.itemID
                append(item, duration: duration, kind: "program", group: group, title: title,
                       hidden: slot?.guide == .hidden, trim: duration < item.duration)
            }
            if config.filler.placement != .before { breakClips(folder: folder, limit: hardEnd, group: group, title: title) }
            if config.filler.placement == .after && slot?.filler != ProgramSlot.Filler.none { padding(folder: folder, limit: hardEnd, group: group, title: title) }
            stamp(begin, commit: time)
        }

        if config.mode == .simple {
            let ordered = ProgramList.order(programs, mode: simpleOrder)
            let builder = PlayoutBuilder(channelID: channelID, mode: simpleOrder, programs: ordered, calendar: calendar,
                                         keepPartsTogether: config.keepPartsTogether, randomStart: config.randomStart)
            guard !programs.isEmpty else { gap(to: until, filler: true, folder: config.filler.folder, group: nil); return output }
            while time < until {
                let prior = state.lastItem.map { AiringDraft(start: time, end: time, itemID: $0, seqIndex: state.lastIndex, seqDay: state.lastDay) }
                guard let next = builder.build(from: time, until: time + 1, resume: prior).first,
                      let item = programs.first(where: { $0.itemID == next.itemID }) else { break }
                var unit = [item]
                if config.keepPartsTogether, let part = item.partKey {
                    let sequence = builder.sequence(day: next.seqDay)
                    unit = Array(sequence.dropFirst(next.seqIndex).prefix { $0.partKey == part })
                }
                state.lastIndex = next.seqIndex + unit.count - 1; state.lastDay = next.seqDay
                emit(unit, limit: nil, slot: nil, key: "simple")
            }
            return output
        }

        if config.randomStart, state.randomSeedStart == nil { state.randomSeedStart = start }
        var date = calendar.startOfDay(for: Date(timeIntervalSince1970: Double(start)))
        while Int(date.timeIntervalSince1970) < until {
            guard let tomorrow = calendar.date(byAdding: .day, value: 1, to: date) else { break }
            let dayStart = Int(date.timeIntervalSince1970), dayEnd = Int(tomorrow.timeIntervalSince1970)
            let dayKey = day(dayStart)
            guard let template = config.template(on: date, calendar: calendar) else {
                gap(to: dayEnd, filler: false, folder: nil, group: nil); date = tomorrow; continue
            }
            let slots = config.shuffleSlots ? seededShuffle(template.slots, seed: dailySeed(channelID: channelID, day: dayKey)) : template.slots
            func scheduled(_ minute: Int) -> Int {
                let value = calendar.date(bySettingHour: minute / 60, minute: minute % 60, second: 0, of: date,
                                          matchingPolicy: .nextTime, repeatedTimePolicy: .first, direction: .forward) ?? date
                return Int(value.timeIntervalSince1970)
            }
            for (index, slot) in slots.enumerated() {
                let key = template.id + "/" + slot.id
                if state.completed[key] == dayKey { continue }
                let nextTime = config.shuffleSlots ? dayEnd : slots.dropFirst(index + 1).compactMap(\.startMinute).first.map(scheduled) ?? dayEnd
                let planned = config.shuffleSlots ? time : slot.startMinute.map(scheduled) ?? time
                let resuming = state.activeSlot == key && state.activeDay == dayKey
                if !resuming && nextTime <= start && planned < start { continue }
                if !resuming && planned < time && slot.startMinute != nil && slot.skipIfLate && planned >= start { continue }
                if planned > time { gap(to: planned, filler: false, folder: nil, group: nil) }
                if time >= dayEnd { break }
                sourceTemplateID = template.id; sourceSlotID = slot.id
                if !resuming {
                    state.activeSlot = key; state.activeDay = dayKey; state.consumed = 0; state.slotBegan = time; state.activeGroup = nil
                }
                var list = sources[key] ?? []
                if slot.rotation != .mix {
                    var groups = ProgramList.showGroups(list)
                    if slot.rotation == .shuffled, !groups.isEmpty { groups = seededShuffle(groups, seed: stableHash(key) ^ UInt64(state.rotations[key, default: 0] / groups.count)) }
                    if !groups.isEmpty {
                        if let active = state.activeGroup, let group = groups.first(where: { $0.first?.showKey == active }) { list = group }
                        else {
                            list = groups[state.rotations[key, default: 0] % groups.count]
                            state.activeGroup = list.first?.showKey
                            state.rotations[key, default: 0] += 1
                        }
                    }
                }
                switch slot.order {
                case .inOrder: list = ProgramList.order(list, mode: .releaseDate)
                case .seasonEpisode: list = ProgramList.order(list, mode: .seasonEpisode)
                case .show: list = ProgramList.order(list, mode: .show)
                case .season: list = ProgramList.order(list, mode: .season)
                case .miniMarathon: list = ProgramList.order(list, mode: .miniMarathon)
                case .shuffleShows: list = ProgramList.showGroups(list).flatMap { $0 }
                default: break
                }
                let units = ProgramList.playUnits(list, keepParts: config.keepPartsTogether || slot.amount == .episodeParts)
                let positionKey = key + (state.activeGroup.map { ":" + $0 } ?? "")
                if config.randomStart && state.positions[positionKey] == nil && !units.isEmpty {
                    var rng = SplitMix64(seed: stableHash(positionKey) ^ UInt64(max(0, state.randomSeedStart ?? start)))
                    state.positions[positionKey] = rng.next(below: units.count)
                }
                let deadline: Int? = slot.amount == .duration ? state.slotBegan + slot.minutes * 60 : slot.amount == .untilNext ? max(time, nextTime) : nil
                let target: Int
                switch slot.amount { case .one, .episodeParts: target = 1; case .count: target = slot.count; case .all: target = units.count; default: target = Int.max }
                while !units.isEmpty && state.consumed < target && (deadline.map { time < $0 } ?? true) && time < dayEnd {
                    var selected: [ProgramCandidate]?
                    for _ in 0...slot.discardAttempts {
                        let cursor = state.positions[positionKey, default: 0]
                        var unitIndex = cursor % units.count
                        let seed = stableHash(positionKey) ^ UInt64(channelID)
                        var order = units
                        if slot.order == .shuffle { order = seededShuffle(units, seed: seed &+ UInt64(cursor / units.count)) }
                        if slot.order == .shuffleShows {
                            let shows = seededShuffle(ProgramList.showGroups(list), seed: seed &+ UInt64(cursor / units.count))
                            order = ProgramList.playUnits(shows.flatMap { $0 }, keepParts: config.keepPartsTogether || slot.amount == .episodeParts)
                        }
                        if slot.order == .random { var rng = SplitMix64(seed: seed &+ UInt64(cursor)); unitIndex = rng.next(below: units.count) }
                        let unit = order[unitIndex]
                        state.positions[positionKey] = cursor + 1
                        if deadline == nil || slot.trim || unit.reduce(0, { $0 + $1.duration }) <= deadline! - time { selected = unit; break }
                    }
                    guard let selected else { break }
                    state.consumed += 1; state.lastIndex = state.positions[positionKey, default: 1] - 1; state.lastDay = dayKey
                    emit(selected, limit: deadline, slot: slot, key: key)
                }
                if let deadline, time < deadline, slot.tail != .next {
                    let folder = slot.filler == .none ? nil : slot.filler == .folder ? slot.fillerFolder : config.filler.folder
                    gap(to: deadline, filler: slot.tail == .filler && slot.filler != .none, folder: folder,
                        group: slot.guide == .block ? key + ":" + dayKey : output.last?.guideGroup,
                        title: slot.guide == .block ? slot.title : nil)
                }
                state.activeSlot = nil; state.activeGroup = nil; state.completed[key] = dayKey
                if !output.isEmpty { stamp(output.count - 1, commit: time) }
                sourceTemplateID = nil; sourceSlotID = nil
            }
            gap(to: dayEnd, filler: false, folder: nil, group: nil)
            date = tomorrow
        }
        return output
    }
}
