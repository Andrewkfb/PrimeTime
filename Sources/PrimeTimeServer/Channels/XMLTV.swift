import Foundation
import PrimeTimeCore

/// Renders the guide as XMLTV (https://wiki.xmltv.org/index.php/XMLTVFormat) for other players and EPG tools.
/// Guide data only: PrimeTime does not generate streams, so there are no playable channel URLs here.
enum XMLTV {
    /// Channel IDs are stable across renumbering.
    static func channelID(_ id: Int) -> String { "primetime.\(id)" }

    static func render(_ guide: GuideResponse, baseURL: String?) -> String {
        var out = #"<?xml version="1.0" encoding="UTF-8"?>"# + "\n"
        out += #"<tv generator-info-name="PrimeTime">"# + "\n"
        for entry in guide.channels {
            let channel = entry.channel
            out += "  <channel id=\"\(attribute(channelID(channel.id)))\">\n"
            out += "    <display-name>\(text(channel.name))</display-name>\n"
            out += "    <display-name>\(channel.number)</display-name>\n"
            if let icon = absolute(channel.logoURL, baseURL: baseURL) { out += "    <icon src=\"\(attribute(icon))\"/>\n" }
            out += "  </channel>\n"
        }
        for entry in guide.channels {
            for airing in entry.airings where airing.end > airing.start {
                out += programme(airing, channel: entry.channel, baseURL: baseURL)
            }
        }
        return out + "</tv>\n"
    }

    private static func programme(_ airing: Airing, channel: ChannelSummary, baseURL: String?) -> String {
        var out = "  <programme start=\"\(time(airing.start))\" stop=\"\(time(airing.end))\" channel=\"\(attribute(channelID(channel.id)))\">\n"
        out += "    <title>\(text(airing.title))</title>\n"
        if let subtitle = airing.subtitle, !subtitle.isEmpty { out += "    <sub-title>\(text(subtitle))</sub-title>\n" }
        if let overview = airing.overview, !overview.isEmpty { out += "    <desc>\(text(overview))</desc>\n" }
        if let category = category(airing) { out += "    <category>\(category)</category>\n" }
        if let image = airing.imageURL, let url = absolute(image, baseURL: baseURL) { out += "    <icon src=\"\(attribute(url))\"/>\n" }
        if let year = airing.year, year > 0 { out += "    <date>\(year)</date>\n" }
        if airing.kind == "episode", let season = airing.seasonNumber, let episode = airing.episodeNumber, season >= 0, episode > 0 {
            out += "    <episode-num system=\"xmltv_ns\">\(season > 0 ? season - 1 : 0).\(episode - 1).</episode-num>\n"
            out += "    <episode-num system=\"onscreen\">S\(season)E\(episode)</episode-num>\n"
        }
        if let rating = airing.officialRating, !rating.isEmpty { out += "    <rating><value>\(text(rating))</value></rating>\n" }
        return out + "  </programme>\n"
    }

    private static func category(_ airing: Airing) -> String? {
        switch airing.airingKind ?? "program" {
        case "live": return "Live"
        case "filler", "fallback", "offAir": return nil
        default: break
        }
        switch airing.kind {
        case "movie": return "Movie"
        case "episode": return "Series"
        case "video": return "Video"
        default: return nil
        }
    }

    /// `YYYYMMDDHHMMSS +0000`, always UTC so Linux and macOS agree.
    static func time(_ date: Date) -> String {
        let seconds = Int(date.timeIntervalSince1970.rounded(.down))
        let days = Int((Double(seconds) / 86_400).rounded(.down))
        let secondOfDay = seconds - days * 86_400
        // Civil-from-days (Howard Hinnant).
        let z = days + 719_468
        let era = (z >= 0 ? z : z - 146_096) / 146_097
        let dayOfEra = z - era * 146_097
        let yearOfEra = (dayOfEra - dayOfEra / 1_460 + dayOfEra / 36_524 - dayOfEra / 146_096) / 365
        let dayOfYear = dayOfEra - (365 * yearOfEra + yearOfEra / 4 - yearOfEra / 100)
        let mp = (5 * dayOfYear + 2) / 153
        let day = dayOfYear - (153 * mp + 2) / 5 + 1
        let month = mp < 10 ? mp + 3 : mp - 9
        let year = yearOfEra + era * 400 + (month <= 2 ? 1 : 0)
        func pad(_ value: Int, _ width: Int) -> String {
            let digits = String(value)
            return String(repeating: "0", count: max(0, width - digits.count)) + digits
        }
        return pad(year, 4) + pad(month, 2) + pad(day, 2) + pad(secondOfDay / 3600, 2)
            + pad(secondOfDay % 3600 / 60, 2) + pad(secondOfDay % 60, 2) + " +0000"
    }

    private static func absolute(_ url: String, baseURL: String?) -> String? {
        guard !url.isEmpty else { return nil }
        if url.hasPrefix("http://") || url.hasPrefix("https://") { return url }
        guard let baseURL, url.hasPrefix("/") else { return nil }
        return baseURL + url
    }

    /// Escapes text content and drops characters XML 1.0 forbids.
    static func text(_ value: String) -> String {
        var out = ""
        for scalar in value.unicodeScalars {
            switch scalar.value {
            case 0x9, 0xA, 0xD, 0x20...0xD7FF, 0xE000...0xFFFD, 0x10000...0x10FFFF:
                switch scalar {
                case "&": out += "&amp;"
                case "<": out += "&lt;"
                case ">": out += "&gt;"
                default: out.unicodeScalars.append(scalar)
                }
            default: continue
            }
        }
        return out
    }

    static func attribute(_ value: String) -> String {
        text(value).replacingOccurrences(of: "\"", with: "&quot;").replacingOccurrences(of: "'", with: "&apos;")
    }
}
