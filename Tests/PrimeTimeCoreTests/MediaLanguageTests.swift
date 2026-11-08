import PrimeTimeCore
import Testing

@Test func rememberedMediaLanguageUsesTagsNotTrackPositions() {
    #expect(MediaLanguage.preferredIndex(for: "en-GB", in: ["en-US", "fr", "en-GB"]) == 2)
    #expect(MediaLanguage.preferredIndex(for: "en_GB", in: ["fr", "en-US"]) == 1)
    #expect(MediaLanguage.preferredIndex(for: "fr", in: ["eng", "fre"]) == 1)
    #expect(MediaLanguage.preferredIndex(for: "de", in: ["ger"]) == 0)
    #expect(MediaLanguage.preferredIndex(for: "es", in: ["fr", "en"]) == nil)
    #expect(MediaLanguage.preferredIndex(for: "en", in: []) == nil)
    #expect(MediaLanguage.preferredIndex(for: nil, in: ["en"]) == nil)
    #expect(MediaLanguage.preferredIndex(for: "und", in: ["und"]) == nil)
    #expect(MediaLanguage.preferredIndex(for: "en", in: [nil, "und"]) == nil)
}
