import PrimeTimeCore
import SwiftUI

struct LibraryView: View {
    let model: AppModel
    @State private var selected: OnDemandItem?
    @State private var selectedSeason: Int?

    var body: some View {
        ZStack {
            LinearGradient(colors: [Color(red: 0.10, green: 0.11, blue: 0.18), Color(red: 0.025, green: 0.025, blue: 0.045)],
                           startPoint: .topLeading, endPoint: .bottomTrailing)
            VStack(alignment: .leading, spacing: 24) {
                HStack(spacing: 26) {
                    BrandMark(size: 52)
                    Text("Library").font(.system(size: 48, weight: .bold))
                    Spacer()
                    Button("Guide") { model.openGuide() }
                    Button("Settings") { model.openSettings() }
                }
                .padding(.bottom, 16)
                if let selected, let detail = model.onDemand.detail,
                   detail.item.id == selected.id && detail.item.kind == selected.kind {
                    detailView(detail)
                } else if selected != nil {
                    VStack(spacing: 24) {
                        ProgressView()
                        Text(model.onDemand.error ?? "Loading details…").foregroundStyle(Theme.ink2)
                    }.frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    shelves
                }
            }
            .padding(.horizontal, 90).padding(.top, 46).padding(.bottom, 45)
        }
        .foregroundStyle(Theme.ink)
        .onExitCommand {
            if selected != nil { selected = nil } else { model.leaveLibrary() }
        }
        .onAppear { selected = model.onDemand.detail?.item }
    }

    private var shelves: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 38) {
                if let error = model.onDemand.error {
                    Text(error).foregroundStyle(Theme.ink2)
                    Button("Retry") { if let api = model.api { Task { await model.onDemand.load(api: api) } } }
                }
                ForEach(Array(model.onDemand.home.shelves.enumerated()), id: \.offset) { _, shelf in
                    VStack(alignment: .leading, spacing: 18) {
                        Text(shelf.title == "Videos" ? "Video folders" : shelf.title).font(.system(size: 34, weight: .semibold))
                        if shelf.items.isEmpty {
                            Text(shelf.title == "Continue Watching" ? "Nothing in progress yet" : "Nothing here yet")
                                .font(.system(size: 24)).foregroundStyle(Theme.ink3)
                        } else {
                            ScrollView(.horizontal) {
                                LazyHStack(spacing: 22) {
                                    ForEach(shelf.items, id: \.libraryIdentity) { item in
                                        Button { open(item) } label: { LibraryCard(item: item, api: model.api) }
                                            .buttonStyle(.card)
                                            .contextMenu {
                                                if canFavorite(item) {
                                                    Button(item.favorite ? "Remove Favorite" : "Add Favorite") {
                                                        Task { await model.onDemand.favorite(item) }
                                                    }
                                                }
                                            }
                                    }
                                }
                                .padding(.vertical, 12)
                            }
                        }
                    }
                }
            }
            .padding(.bottom, 60)
        }
    }

    private func open(_ item: OnDemandItem) {
        selected = item
        selectedSeason = nil
        Task { await model.onDemand.open(item) }
    }

    private func canFavorite(_ item: OnDemandItem) -> Bool {
        ["movie", "series", "episode", "video", "videoGroup", "primeCollection"].contains(item.kind)
    }

    private func detailView(_ detail: OnDemandDetail) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 28) {
                Button("‹ Library") { selected = nil }
                HStack(alignment: .top, spacing: 44) {
                    LibraryArtwork(path: detail.item.imageURL, api: model.api).frame(width: 300, height: 300 / detail.item.artworkAspectRatio)
                    VStack(alignment: .leading, spacing: 19) {
                        Text(detail.item.title).font(.system(size: 56, weight: .bold))
                        if let subtitle = detail.item.subtitle { Text(subtitle).font(.system(size: 27)).foregroundStyle(Theme.ink2) }
                        if let overview = detail.overview { Text(overview).font(.system(size: 25)).foregroundStyle(Theme.ink2).lineLimit(5) }
                        HStack(spacing: 18) {
                            if detail.streamURL != nil {
                                Button(detail.item.positionTicks > 0 && !detail.item.played ? "Resume" : "Play") {
                                    model.openOnDemand(detail.item)
                                }
                                if detail.item.positionTicks > 0 {
                                    Button("Play from Beginning") { model.openOnDemand(detail.item, fromBeginning: true) }
                                }
                            } else if detail.nextItemID != nil {
                                Button(detail.item.kind == "series" ? "Play Next Episode" : "Play All") {
                                    model.openOnDemand(detail.item)
                                }
                            }
                            if !detail.children.isEmpty {
                                Button("Shuffle") { model.openOnDemand(detail.item, shuffled: true) }
                            }
                            if ["movie", "series", "episode", "video", "videoGroup", "primeCollection"].contains(detail.item.kind) {
                                Button(detail.item.favorite ? "★ Favorite" : "☆ Favorite") {
                                    Task { await model.onDemand.favorite() }
                                }
                            }
                        }
                        .font(.system(size: 25))
                        if detail.item.kind == "videoGroup" {
                            Button(detail.numberedCourse ? "Numbered course: On" : "Numbered course: Off") {
                                Task { await model.onDemand.setNumberedCourse(!detail.numberedCourse) }
                            }
                        }
                        if let channel = detail.channels.first {
                            Text(channel.current ? "On now on \(channel.number)" : "Next airing on \(channel.number) · \(channel.starts.formatted(date: .abbreviated, time: .shortened))")
                                .font(.system(size: 24)).foregroundStyle(Theme.ink2)
                            Button("Watch on \(channel.number)") {
                                if let found = model.channels.first(where: { $0.number == channel.number }) { model.tune(found) }
                            }
                        }
                    }
                }
                if let parent = detail.parent { Button("‹ " + parent.title) { open(parent) } }
                if let folders = detail.folders, !folders.isEmpty {
                    Text("Folders").font(.system(size: 36, weight: .semibold))
                    ScrollView(.horizontal) {
                        HStack(spacing: 22) {
                            ForEach(folders) { folder in
                                Button { open(folder) } label: { LibraryCard(item: folder, api: model.api) }.buttonStyle(.card)
                            }
                        }
                    }
                }
                if !detail.children.isEmpty {
                    Text(detail.item.kind == "series" ? "Episodes" : "Items")
                        .font(.system(size: 36, weight: .semibold)).padding(.top, 12)
                    if detail.item.kind == "series" {
                        let seasons = Array(Set(detail.children.compactMap(\.seasonNumber))).sorted()
                        HStack(spacing: 14) {
                            ForEach(seasons, id: \.self) { season in
                                Button(season == 0 ? "Specials" : "Season \(season)") { selectedSeason = season }
                                    .tint((selectedSeason ?? seasons.first) == season ? .white : Theme.ink2)
                            }
                        }
                        childRow(detail.children.filter { $0.seasonNumber == (selectedSeason ?? seasons.first) }, numbered: false)
                    } else {
                        childRow(detail.children, numbered: detail.numberedCourse)
                    }
                }
                if !detail.similar.isEmpty {
                    Text("More Like This").font(.system(size: 36, weight: .semibold)).padding(.top, 12)
                    ScrollView(.horizontal) {
                        HStack(spacing: 22) {
                            ForEach(detail.similar) { item in
                                Button { open(item) } label: { LibraryCard(item: item, api: model.api) }
                                    .buttonStyle(.card)
                            }
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.bottom, 70)
        }
    }

    private func childRow(_ items: [OnDemandItem], numbered: Bool) -> some View {
        ScrollView(.horizontal) {
            LazyHStack(spacing: 18) {
                ForEach(Array(items.enumerated()), id: \.element.id) { index, item in
                    Button { model.openOnDemand(item) } label: {
                        VStack(alignment: .leading, spacing: 8) {
                            LibraryArtwork(path: item.imageURL, api: model.api).frame(width: 225, height: 225 / item.artworkAspectRatio)
                            Text(numbered ? "\(index + 1). \(item.title)" : item.title).lineLimit(2)
                            if item.played { Text("✓ Watched").foregroundStyle(Theme.ink3) }
                            else if item.positionTicks > 0 { Text("In progress").foregroundStyle(Theme.ink3) }
                        }
                        .font(.system(size: 21)).frame(width: 225, alignment: .leading)
                    }
                    .disabled(!item.playable)
                    .contextMenu {
                        if canFavorite(item) {
                            Button(item.favorite ? "Remove Favorite" : "Add Favorite") {
                                Task { await model.onDemand.favorite(item) }
                            }
                        }
                    }
                }
            }
            .padding(.vertical, 12)
        }
    }
}

private struct LibraryCard: View {
    let item: OnDemandItem
    let api: APIClient?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            LibraryArtwork(path: item.imageURL, api: api).frame(width: 230, height: 230 / item.artworkAspectRatio)
            Text(item.title).font(.system(size: 24, weight: .semibold)).lineLimit(2)
            if let subtitle = item.subtitle { Text(subtitle).font(.system(size: 19)).foregroundStyle(Theme.ink3).lineLimit(1) }
            if item.positionTicks > 0, !item.played, let duration = item.runtimeTicks, duration > 0 {
                ProgressView(value: min(1, Double(item.positionTicks) / Double(duration)))
            }
        }
        .frame(width: 230, alignment: .leading)
    }
}

private extension OnDemandItem {
    var libraryIdentity: String { "\(kind):\(id)" }
    var artworkAspectRatio: CGFloat {
        switch kind {
        case "primeCollection", "jellyfinCollection", "episode": 16.0 / 9
        case "video", "videoGroup": 4.0 / 3
        default: 2.0 / 3
        }
    }
}

private struct LibraryArtwork: View {
    let path: String?
    let api: APIClient?

    var body: some View {
        GeometryReader { geometry in
            AsyncImage(url: path.flatMap { api?.url($0) }) { image in
                image.resizable().scaledToFill()
            } placeholder: {
                Rectangle().fill(.white.opacity(0.09)).overlay(Image(systemName: "play.rectangle").font(.system(size: 42)))
            }
            .frame(width: geometry.size.width, height: geometry.size.height)
            .clipped()
            .clipShape(RoundedRectangle(cornerRadius: 12))
        }
    }
}
