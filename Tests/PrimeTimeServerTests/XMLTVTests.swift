import Foundation
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

@Test func xmltvTimesAreUTCAcrossEpochBoundaries() {
    #expect(XMLTV.time(Date(timeIntervalSince1970: 0)) == "19700101000000 +0000")
    #expect(XMLTV.time(Date(timeIntervalSince1970: 1_800_000_000)) == "20270115080000 +0000")
    #expect(XMLTV.time(Date(timeIntervalSince1970: 951_782_400)) == "20000229000000 +0000") // leap day
    #expect(XMLTV.time(Date(timeIntervalSince1970: -1)) == "19691231235959 +0000")
}

@Test func xmltvEscapesAndDropsInvalidCharacters() {
    #expect(XMLTV.text("Heat & <Lost> \u{0}\u{8}ok\u{1F600}") == "Heat &amp; &lt;Lost&gt; ok\u{1F600}")
    #expect(XMLTV.attribute(#"a"b'c&d"#) == "a&quot;b&apos;c&amp;d")
}

@Test func xmltvRendersChannelsProgrammesAndEpisodeNumbers() throws {
    let start = Date(timeIntervalSince1970: 1_800_000_000)
    let channel = ChannelSummary(id: 7, number: 101, name: "Heat & Lost", logoURL: "/api/channels/7/logo", favorite: false,
                                 groupIDs: [], orderMode: .custom, entryCount: 2)
    let movie = Airing(id: 1, channelID: 7, start: start, end: start.addingTimeInterval(3600), itemID: 1, kind: "movie",
                       title: "Heat", year: 1995, officialRating: "R", overview: "A <heist> & more.", imageURL: "/api/images/items/1")
    let episode = Airing(id: 2, channelID: 7, start: start.addingTimeInterval(3600), end: start.addingTimeInterval(7200), itemID: 2,
                         kind: "episode", title: "Lost", subtitle: "S1 E2 · Pilot", seasonNumber: 1, episodeNumber: 2)
    let empty = Airing(id: 3, channelID: 7, start: start, end: start, itemID: 3, kind: "movie", title: "Zero")
    let guide = GuideResponse(from: start, to: start.addingTimeInterval(7200), totalChannels: 1,
                              channels: [GuideChannel(channel: channel, airings: [movie, episode, empty])])
    let xml = XMLTV.render(guide, baseURL: "http://nas:8080")
    #expect(xml.hasPrefix(#"<?xml version="1.0" encoding="UTF-8"?>"#))
    #expect(xml.contains(#"<channel id="primetime.7">"#))
    #expect(xml.contains("<display-name>Heat &amp; Lost</display-name>"))
    #expect(xml.contains("<display-name>101</display-name>"))
    #expect(xml.contains(#"<icon src="http://nas:8080/api/channels/7/logo"/>"#))
    #expect(xml.contains(#"<programme start="20270115080000 +0000" stop="20270115090000 +0000" channel="primetime.7">"#))
    #expect(xml.contains("<desc>A &lt;heist&gt; &amp; more.</desc>"))
    #expect(xml.contains("<date>1995</date>") && xml.contains("<category>Movie</category>"))
    #expect(xml.contains("<rating><value>R</value></rating>"))
    #expect(xml.contains(#"<episode-num system="xmltv_ns">0.1.</episode-num>"#))
    #expect(xml.contains(#"<episode-num system="onscreen">S1E2</episode-num>"#))
    #expect(!xml.contains("Zero")) // zero-length airings are skipped
    #expect(xml.hasSuffix("</tv>\n"))
    // Without a trustworthy base URL, relative icons are omitted rather than emitted as broken links.
    #expect(!XMLTV.render(guide, baseURL: nil).contains("<icon"))
    #if canImport(Darwin)
    final class Checker: NSObject, XMLParserDelegate { var error: Error?; func parser(_ p: XMLParser, parseErrorOccurred e: Error) { error = e } }
    let parser = XMLParser(data: Data(xml.utf8)), checker = Checker()
    parser.delegate = checker
    #expect(parser.parse() && checker.error == nil)
    #endif
}
