import PrimeTimeCore
import SwiftUI

/// The guide grid over live video. Focus is drawn from the model (`GuideCursor`), not the focus engine,
/// so up and down keep the time like a cable guide and holds can jump. Only the rows on screen are built.
struct GuideView: View {
    let model: AppModel
    var guide: GuideModel { model.guide }

    static let left: CGFloat = 80
    static let width: CGFloat = 1760
    static let channelColumn: CGFloat = 332
    static var gridWidth: CGFloat { width - channelColumn }
    static let rowHeight: CGFloat = 96
    static let gridTop: CGFloat = 530

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { context in
            let now = context.date
            ZStack(alignment: .topLeading) {
                Rectangle().fill(.ultraThinMaterial)
                LinearGradient(stops: [.init(color: Color(white: 0.03).opacity(0.62), location: 0),
                                       .init(color: Color(white: 0.03).opacity(0.86), location: 0.34),
                                       .init(color: Color(white: 0.03).opacity(0.95), location: 1)],
                               startPoint: .top, endPoint: .bottom)
                topBar(now: now)
                tabBar.frame(width: 1920).offset(y: 40)
                GuidePreview(model: model, now: now).offset(x: Self.left, y: 150)
                filters.offset(x: Self.left, y: 404)
                ruler.offset(x: Self.left, y: 484)
                grid(now: now).offset(x: Self.left, y: Self.gridTop)
                nowLine(now: now)
                Text("Hold Select: favorite  ·  Play/Pause: channel number  ·  Hold ↑/↓: jump (if enabled)")
                    .font(.system(size: 20)).foregroundStyle(Theme.ink3)
                    .frame(width: Self.width, alignment: .leading).offset(x: Self.left, y: 1032)
            }
            .frame(width: 1920, height: 1080, alignment: .topLeading)
            .foregroundStyle(Theme.ink)
        }
        .onAppear { guide.cursor.catchUp(now: Date()) }
        .task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(60))
                if !Task.isCancelled { guide.invalidate() }
            }
        }
    }

    // MARK: Chrome

    private func topBar(now: Date) -> some View {
        HStack {
            HStack(spacing: 14) {
                BrandMark(size: 44)
                Text("PrimeTime").font(.system(size: 30, weight: .heavy))
            }
            Spacer()
            HStack(spacing: 30) {
                HStack(spacing: 10) {
                    KeyCap(text: "⏯")
                    Text("Number · ↑ to Library and Settings")
                    if let channel = model.live.channel {
                        KeyCap(text: "Menu").padding(.leading, 14)
                        Text("Back to \(channel.number)")
                    }
                }
                .font(.system(size: 22)).foregroundStyle(Theme.ink3)
                Text(Format.time(now)).font(.system(size: 34, weight: .semibold)).monospacedDigit().foregroundStyle(Theme.ink2)
            }
        }
        .frame(width: Self.width)
        .offset(x: Self.left, y: 56)
    }

    private var tabBar: some View {
        let focused = guide.cursor.zone == .tabs
        return HStack(spacing: 6) {
            TabPill(title: "Guide", symbol: nil, selected: true, focused: focused && guide.tabFocus == 0)
            Rectangle().fill(.white.opacity(0.14)).frame(width: 1.5, height: 34).padding(.horizontal, 4)
            TabPill(title: "Library", symbol: nil, selected: false, focused: focused && guide.tabFocus == 1)
            Rectangle().fill(.white.opacity(0.14)).frame(width: 1.5, height: 34).padding(.horizontal, 4)
            TabPill(title: nil, symbol: "gearshape.fill", selected: false, focused: focused && guide.tabFocus == 2)
        }
        .padding(8)
        .glass(cornerRadius: 40)
    }

    private var filters: some View {
        HStack(spacing: 12) {
            ForEach(model.filters, id: \.filter) { item in
                let selected = item.filter == model.filter
                let focused = selected && guide.cursor.zone == .filters
                HStack(spacing: 10) {
                    if item.filter == .favorites {
                        Image(systemName: "star.fill").font(.system(size: 22)).foregroundStyle(focused ? Theme.starOnLight : Theme.star)
                    }
                    Text(item.name).font(.system(size: 24, weight: .semibold))
                    Text(String(item.count)).font(.system(size: 18, weight: .bold)).monospacedDigit()
                        .foregroundStyle(focused ? Theme.focusInk.opacity(0.45) : (selected ? Theme.ink3 : Theme.ink4))
                }
                .padding(.horizontal, 26)
                .frame(height: 56)
                .foregroundStyle(focused ? Theme.focusInk : (selected ? Theme.ink : Theme.ink2))
                .background(Capsule().fill(focused ? Theme.focus : .white.opacity(selected ? 0.2 : 0.07)))
                .scaleEffect(focused ? 1.08 : 1)
                .shadow(color: .black.opacity(focused ? 0.4 : 0), radius: 14, y: 12)
            }
        }
        .animation(.easeOut(duration: 0.2), value: model.filter)
        .animation(.easeOut(duration: 0.2), value: guide.cursor.zone)
    }

    private var ruler: some View {
        let cursor = guide.cursor
        let pointsPerSecond = Self.gridWidth / CGFloat(cursor.windowMinutes * 60)
        return ZStack(alignment: .topLeading) {
            Text(Format.day(cursor.windowStart)).font(.system(size: 22, weight: .bold)).foregroundStyle(Theme.ink2).offset(y: 6)
            ForEach(cursor.rulerMarks, id: \.self) { mark in
                Text(Format.time(mark))
                    .font(.system(size: 22, weight: .semibold)).monospacedDigit()
                    .foregroundStyle(Theme.ink3)
                    .padding(.leading, 12)
                    .frame(height: 30)
                    .overlay(alignment: .leading) { Rectangle().fill(.white.opacity(0.14)).frame(width: 1.5) }
                    .offset(x: Self.channelColumn + mark.timeIntervalSince(cursor.windowStart) * pointsPerSecond, y: 6)
            }
        }
        .frame(width: Self.width, height: 40, alignment: .topLeading)
    }

    private func nowLine(now: Date) -> some View {
        let cursor = guide.cursor
        let x = Self.left + Self.channelColumn
            + CGFloat(now.timeIntervalSince(cursor.windowStart)) * Self.gridWidth / CGFloat(cursor.windowMinutes * 60)
        return Group {
            if x >= Self.left + Self.channelColumn, x <= Self.left + Self.width {
                ZStack(alignment: .top) {
                    RoundedRectangle(cornerRadius: 2).fill(Theme.now).frame(width: 3)
                    Circle().fill(Theme.now).frame(width: 16, height: 16).offset(y: -4)
                }
                .shadow(color: Theme.now.opacity(0.7), radius: 7)
                .frame(height: 1080 - 484)
                .offset(x: x - 1.5, y: 484)
                .allowsHitTesting(false)
            }
        }
    }

    // MARK: Grid

    private func grid(now: Date) -> some View {
        let rows = guide.rows
        let first = max(0, guide.topRow - 1), last = min(rows.count - 1, guide.topRow + GuideModel.visibleRows + 1)
        return ZStack(alignment: .topLeading) {
            if rows.isEmpty {
                VStack(alignment: .leading, spacing: 12) {
                    Text(model.filter == .favorites ? "Your favorite channels live here" : "No channels here yet")
                        .font(.system(size: 34, weight: .bold)).foregroundStyle(Theme.ink2)
                    Text(model.filter == .favorites
                         ? "Hold Select on a channel in All, or use the star on the info banner."
                         : "Add channels to this group in the PrimeTime web admin.")
                        .font(.system(size: 28)).foregroundStyle(Theme.ink3)
                }
                .offset(x: Self.channelColumn, y: 40)
            } else if first <= last {
                ForEach(first...last, id: \.self) { index in
                    GuideRow(model: model, channel: rows[index], row: index, now: now)
                        .offset(y: CGFloat(index - guide.topRow) * Self.rowHeight)
                }
            }
        }
        .frame(width: Self.width, height: 1080 - Self.gridTop, alignment: .topLeading)
        .clipped()
        .mask(LinearGradient(stops: [.init(color: .black, location: 0), .init(color: .black, location: 0.84), .init(color: .clear, location: 1)],
                             startPoint: .top, endPoint: .bottom))
        .animation(model.reduceMotion ? nil : .easeOut(duration: 0.3), value: guide.topRow)
    }
}

private struct GuideRow: View {
    let model: AppModel
    let channel: ChannelSummary
    let row: Int
    let now: Date

    var body: some View {
        let guide = model.guide
        let cursor = guide.cursor
        let focusedRow = cursor.row == row
        let airings = guide.airings(for: channel)
        let focusedID = focusedRow && cursor.zone == .programs ? cursor.focused(in: airings)?.id : nil
        ZStack(alignment: .topLeading) {
            channelCell(focused: focusedRow && cursor.zone == .channels)
            ForEach(cursor.cells(for: airings, now: now), id: \.airing.id) { cell in
                ProgramCell(cell: cell, focused: cell.airing.id == focusedID)
                    .frame(width: max(4, cell.width * GuideView.gridWidth - 8), height: 88)
                    .offset(x: GuideView.channelColumn + cell.x * GuideView.gridWidth)
                    .zIndex(cell.airing.id == focusedID ? 1 : 0)
            }
            if airings.isEmpty {
                Text("Loading…").font(.system(size: 22)).foregroundStyle(Theme.ink4)
                    .frame(height: 88).offset(x: GuideView.channelColumn + 18)
            }
        }
        .frame(width: GuideView.width, height: 88, alignment: .topLeading)
        .zIndex(focusedRow ? 1 : 0)
    }

    private func channelCell(focused: Bool) -> some View {
        let isCurrent = model.live.channel?.id == channel.id
        return HStack(spacing: 16) {
            ChannelLogo(channel: channel, api: model.api, size: 80)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 8) {
                    Text(String(channel.number)).font(.system(size: 28, weight: .heavy)).monospacedDigit()
                    if channel.favorite { Image(systemName: "star.fill").font(.system(size: 20)).foregroundStyle(focused ? Theme.starOnLight : Theme.star) }
                    if isCurrent { Image(systemName: "waveform").font(.system(size: 20, weight: .bold)).foregroundStyle(Theme.now) }
                }
                Text(channel.name).font(.system(size: 21)).foregroundStyle(focused ? Theme.focusInk.opacity(0.55) : Theme.ink3).lineLimit(1)
            }
            Spacer(minLength: 0)
        }
        .padding(.leading, 4).padding(.trailing, 14)
        .frame(width: 318, height: 88)
        .foregroundStyle(focused ? Theme.focusInk : Theme.ink)
        .background(RoundedRectangle(cornerRadius: 18, style: .continuous).fill(focused ? Theme.focus : .clear))
        .scaleEffect(focused ? 1.03 : 1)
        .shadow(color: .black.opacity(focused ? 0.45 : 0), radius: 17, y: 14)
        .animation(.easeOut(duration: 0.2), value: focused)
    }
}

private struct ProgramCell: View {
    var cell: GuideCursor.Cell
    var focused: Bool

    var body: some View {
        let airing = cell.airing
        let tiny = cell.width * GuideView.gridWidth < 78
        ZStack(alignment: .topLeading) {
            GeometryReader { proxy in
                ZStack(alignment: .leading) {
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .fill(focused ? Theme.focus : (cell.isOnNow ? .white.opacity(0.095) : Theme.cell))
                    if cell.isOnNow && airing.airingKind != "live" {
                        // What's already played of the program on now.
                        UnevenRoundedRectangle(topLeadingRadius: 16, bottomLeadingRadius: 16, style: .continuous)
                            .fill(focused ? Color(white: 0.85) : .white.opacity(0.075))
                            .frame(width: proxy.size.width * cell.progress)
                    }
                }
            }
            if !tiny {
                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 6) {
                        if cell.continues { Text("‹").opacity(0.5) }
                        Text(airing.title)
                    }
                    .font(.system(size: 25, weight: .bold))
                    Text(airing.airingKind == "live" ? "Live now" : airing.detailLine.isEmpty ? "\(Format.time(airing.start)) – \(Format.time(airing.end))" : airing.detailLine)
                        .font(.system(size: 20))
                        .foregroundStyle(focused ? Theme.focusInk.opacity(0.55) : Theme.ink3)
                }
                .lineLimit(1)
                .padding(.horizontal, 18).padding(.top, 13)
            }
        }
        .foregroundStyle(focused ? Theme.focusInk : Theme.ink)
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        // Wide programs grow by at most ~24 points, so they don't swamp their neighbors.
        .scaleEffect(focused ? min(1.045, 1 + 24 / max(1, cell.width * GuideView.gridWidth)) : 1)
        .shadow(color: .black.opacity(focused ? 0.55 : 0), radius: 20, y: 16)
        .animation(.easeOut(duration: 0.2), value: focused)
    }
}

/// The focused program, large, above the grid.
private struct GuidePreview: View {
    let model: AppModel
    let now: Date

    var body: some View {
        let guide = model.guide
        HStack(spacing: 44) {
            ZStack(alignment: .topTrailing) {
                RoundedRectangle(cornerRadius: 26, style: .continuous).fill(LinearGradient(colors: [Color(white: 0.11), Color(white: 0.06)],
                                                                                         startPoint: .top, endPoint: .bottom))
                if let airing = guide.focusedAiring {
                    RemoteImage(url: airing.imageURL.flatMap { model.api?.url($0) }) { Color.clear }
                        .frame(width: 412, height: 232)
                        .clipped()
                }
                if let channel = guide.focusedChannel {
                    ChannelLogo(channel: channel, api: model.api, size: 72).padding(16)
                }
            }
            .frame(width: 412, height: 232)
            .clipShape(RoundedRectangle(cornerRadius: 26, style: .continuous))
            .shadow(color: .black.opacity(0.5), radius: 25, y: 20)
            info(guide)
        }
        .frame(width: GuideView.width, height: 232, alignment: .leading)
    }

    @ViewBuilder private func info(_ guide: GuideModel) -> some View {
        if guide.rows.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                Text("FAVORITES").font(.system(size: 22, weight: .bold)).tracking(2.6).foregroundStyle(Theme.ink3)
                Text("Your favorite channels live here").font(.system(size: 58, weight: .heavy)).lineLimit(1)
                Text("Hold Select on any channel in the guide, or use the star on the info banner.")
                    .font(.system(size: 24)).foregroundStyle(Theme.ink3)
            }
        } else if let channel = guide.focusedChannel, let airing = guide.focusedAiring {
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 12) {
                    if airing.airingKind == "live" {
                        Text("LIVE NOW").foregroundStyle(Theme.live)
                    } else if airing.start <= now, airing.end > now {
                        Text("ON NOW").foregroundStyle(Theme.now)
                        Text("\(Format.span(airing.end.timeIntervalSince(now)).uppercased()) LEFT")
                    } else {
                        Text(Calendar.current.isDateInToday(airing.start) ? "LATER TODAY" : Format.day(airing.start).uppercased())
                        Text("·").opacity(0.45)
                        Text("IN \(Format.span(airing.start.timeIntervalSince(now)).uppercased())")
                    }
                }
                .font(.system(size: 22, weight: .bold)).tracking(2.6).foregroundStyle(Theme.ink3)
                Text(airing.title).font(.system(size: 58, weight: .heavy)).lineLimit(1).padding(.top, 6)
                HStack(spacing: 12) {
                    Text(String(channel.number)).fontWeight(.bold).foregroundStyle(Theme.ink)
                    Text(channel.name)
                    Text("·").opacity(0.45)
                    Text(airing.airingKind == "live" ? "Live now" : "\(Format.time(airing.start)) – \(Format.time(airing.end))")
                    if !airing.detailLine.isEmpty {
                        Text("·").opacity(0.45)
                        Text(airing.detailLine)
                    }
                    if let rating = airing.officialRating { RatingChip(text: rating) }
                }
                .font(.system(size: 25)).foregroundStyle(Theme.ink2).lineLimit(1).padding(.top, 8)
                if let overview = airing.overview, !overview.isEmpty {
                    Text(overview).font(.system(size: 24)).foregroundStyle(Theme.ink3).lineLimit(2).lineSpacing(4)
                        .frame(maxWidth: 1150, alignment: .leading).padding(.top, 10)
                }
            }
        } else if let channel = guide.focusedChannel {
            VStack(alignment: .leading, spacing: 8) {
                Text("\(channel.number) \(channel.name)").font(.system(size: 22, weight: .bold)).foregroundStyle(Theme.ink3)
                Text(guide.airings(for: channel).isEmpty ? "Loading the schedule…" : "Nothing scheduled")
                    .font(.system(size: 58, weight: .heavy))
            }
        }
    }
}

private struct TabPill: View {
    var title: String?
    var symbol: String?
    var selected: Bool
    var focused: Bool

    var body: some View {
        Group {
            if let title { Text(title).font(.system(size: 28, weight: .semibold)).padding(.horizontal, 34) }
            if let symbol { Image(systemName: symbol).font(.system(size: 30)).frame(width: 64) }
        }
        .frame(height: 64)
        .foregroundStyle(focused ? Theme.focusInk : (selected ? Theme.ink : Theme.ink2))
        .background(Capsule().fill(focused ? Theme.focus : (selected ? .white.opacity(0.17) : .clear)))
        .scaleEffect(focused ? 1.09 : 1)
        .animation(.easeOut(duration: 0.2), value: focused)
    }
}

struct KeyCap: View {
    var text: String
    var body: some View {
        Text(text)
            .font(.system(size: 18, weight: .semibold))
            .foregroundStyle(Theme.ink2)
            .padding(.horizontal, 10).padding(.vertical, 2)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color(white: 0.09)))
            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Color(white: 0.16), lineWidth: 1))
    }
}
