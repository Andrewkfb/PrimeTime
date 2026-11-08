import Foundation

/// Match a remembered language, never a track index from a different asset.
public enum MediaLanguage {
    public static func preferredIndex(for language: String?, in available: [String?]) -> Int? {
        guard let language, let root = root(language) else { return nil }
        let tag = language.replacingOccurrences(of: "_", with: "-").lowercased()
        if let exact = available.firstIndex(where: { $0?.replacingOccurrences(of: "_", with: "-").lowercased() == tag }) {
            return exact
        }
        return available.firstIndex { $0.flatMap(rootLanguage) == root }
    }

    private static func root(_ tag: String) -> String? { rootLanguage(tag) }

    private static func rootLanguage(_ tag: String) -> String? {
        let code = tag.replacingOccurrences(of: "_", with: "-").split(separator: "-").first.map(String.init)?.lowercased() ?? ""
        guard !code.isEmpty, code != "und", code != "zxx" else { return nil }
        // Normalize the ISO 639 bibliographic aliases still found in MP4 metadata.
        let aliases = ["fre": "fra", "ger": "deu", "chi": "zho", "dut": "nld", "cze": "ces", "gre": "ell",
                       "rum": "ron", "wel": "cym", "slo": "slk", "alb": "sqi", "arm": "hye", "baq": "eus",
                       "bur": "mya", "geo": "kat", "ice": "isl", "mac": "mkd", "may": "msa", "per": "fas", "tib": "bod"]
        return aliases[code] ?? Locale(identifier: code).language.languageCode?.identifier(.alpha3) ?? code
    }
}
