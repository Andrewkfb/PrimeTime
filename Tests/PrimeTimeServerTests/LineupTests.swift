import Foundation
import Hummingbird
import HummingbirdTesting
import NIOCore
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

@Test func lineupExposesCurrentAiringAndScheduleHealthAlongsideUnchangedChannelList() async throws {
    let db = try testDatabase()
    let store = ChannelStore(db: db)
    let now = Int(Date().timeIntervalSince1970)
    let group = try store.createGroup(name: "Movies")
    try db.run("""
        INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, missing) VALUES
        (1, 'movie-1', 'movie', 'Winter Film', 'winter film', 'now', 0),
        (2, 'movie-2', 'movie', 'Missing Film', 'missing film', 'now', 1)
        """)
    let movies = try store.create(.init(name: "Movies", number: 105, favorite: true, groupIDs: [group.id],
                                        entries: [.init(kind: .movie, refID: 1), .init(kind: .movie, refID: 2),
                                                  .init(kind: .collection, refID: 77)]), now: "now")
    let empty = try store.create(.init(name: "Empty", number: 106), now: "now")
    let offAir = try store.create(.init(name: "Off Air", number: 107, entries: [.init(kind: .movie, refID: 1)]), now: "now")
    try db.run("INSERT INTO airings (channel_id, start, end, item_id, seq_index) VALUES (?, ?, ?, 1, 0)", movies, now - 60, now + 600)
    try db.run("INSERT INTO airings (channel_id, start, end, seq_index, airing_kind) VALUES (?, ?, ?, 0, 'offAir')",
               offAir, now - 60, now + 600)

    let services = AppServices(provider: nil, db: db)
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/channels/lineup", method: .get) { response in
            #expect(response.status == .ok)
            let lineup = try JSONDecoder().decode(ChannelLineup.self, from: Data(response.body.readableBytesView))
            #expect(lineup.channels.map(\.channel.id) == [movies, empty, offAir])
            #expect(lineup.channels[0].channel.groupIDs == [group.id])
            #expect(lineup.channels[0].channel.favorite)
            #expect(lineup.channels[0].currentTitle == "Winter Film")
            #expect(lineup.channels[0].channel.entryCount == 3)
            #expect(lineup.channels[0].missingEntries == 2)
            #expect(lineup.channels[0].hasScheduledMedia)
            #expect((590...600).contains(lineup.channels[0].horizonSeconds))
            #expect(lineup.channels[1].currentTitle == nil && lineup.channels[1].horizonSeconds == 0)
            #expect(lineup.channels[2].currentTitle == "Off air" && !lineup.channels[2].hasScheduledMedia)
            #expect(!String(buffer: response.body).contains("streamURL"))
        }
        try await client.execute(uri: "/api/channels", method: .get) { response in
            let channels = try JSONDecoder().decode(ChannelList.self, from: Data(response.body.readableBytesView))
            #expect(channels.channels.map(\.id) == [movies, empty, offAir])
            #expect(!String(buffer: response.body).contains("currentTitle"))
        }
    }
}

@Test func nextLineupNumberIsOnlyAnEstimateAndFullLineupReportsExhaustion() async throws {
    let db = try testDatabase()
    let store = ChannelStore(db: db)
    _ = try store.create(.init(name: "Last number", number: 999), now: "now")
    let services = AppServices(provider: nil, db: db)
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/channels/next-number", method: .get) { response in
            let next = try JSONDecoder().decode(NextChannelNumber.self, from: Data(response.body.readableBytesView))
            #expect(next.number == 1)
        }
        _ = try store.create(.init(name: "Another client", number: 1), now: "now")
        try await client.execute(uri: "/api/channels", method: .post, body: ByteBuffer(string: #"{"name":"Draft number","number":null}"#)) { response in
            #expect(response.status == .ok)
            let detail = try JSONDecoder().decode(ChannelDetail.self, from: Data(response.body.readableBytesView))
            #expect(detail.channel.number == 2)
        }
        try db.run("""
            WITH RECURSIVE numbers(n) AS (VALUES(3) UNION ALL SELECT n + 1 FROM numbers WHERE n < 998)
            INSERT INTO channels (name, number, order_mode, created_at, updated_at)
            SELECT 'Fixture', n, 'custom', 'now', 'now' FROM numbers
            """)
        try await client.execute(uri: "/api/channels/next-number", method: .get) { response in
            let next = try JSONDecoder().decode(NextChannelNumber.self, from: Data(response.body.readableBytesView))
            #expect(next.number == nil)
        }
        try await client.execute(uri: "/api/channels", method: .post, body: ByteBuffer(string: #"{"name":"No free number"}"#)) { response in
            #expect(response.status == .badRequest)
            #expect(String(buffer: response.body).contains("All channel numbers from 1 to 999 are in use"))
        }
    }
}

@Test func renumberConfirmationRequiresThePreviewedMovesEvenAfterConcurrentLineupChanges() async throws {
    let db = try testDatabase()
    let store = ChannelStore(db: db)
    let first = try store.create(.init(name: "First", number: 101), now: "now")
    let services = AppServices(provider: nil, db: db)
    let uri = "/api/channels/renumber"
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: uri, method: .post, body: ByteBuffer(string: #"{"start":201,"step":1}"#)) { response in
            let plan = try JSONDecoder().decode(RenumberResponse.self, from: Data(response.body.readableBytesView))
            #expect(!plan.applied && plan.changes.first?.to == 201)
        }
        let second = try store.create(.init(name: "Second", number: 102), now: "now")
        try await client.execute(uri: uri, method: .post, body: ByteBuffer(string: """
            {"start":201,"step":1,"apply":true,"expected":[{"channelID":\(first),"from":101,"to":201}]}
            """)) { response in
            let plan = try JSONDecoder().decode(RenumberResponse.self, from: Data(response.body.readableBytesView))
            #expect(!plan.applied && plan.changes.map(\.channelID) == [first, second])
        }
        #expect(try store.summaries().map(\.number) == [101, 102])
        try await client.execute(uri: uri, method: .post, body: ByteBuffer(string: """
            {"start":201,"step":1,"apply":true,"expected":[
              {"channelID":\(first),"from":101,"to":201},{"channelID":\(second),"from":102,"to":202}]}
            """)) { response in
            let plan = try JSONDecoder().decode(RenumberResponse.self, from: Data(response.body.readableBytesView))
            #expect(plan.applied)
        }
        #expect(try store.summaries().map(\.number) == [201, 202])
    }
}
