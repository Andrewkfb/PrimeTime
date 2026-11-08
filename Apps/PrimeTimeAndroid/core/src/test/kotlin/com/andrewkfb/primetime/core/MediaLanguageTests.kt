package com.andrewkfb.primetime.core

import kotlin.test.*

class MediaLanguageTests {
    @Test fun rememberedLanguageUsesTagsNotTrackPositions() {
        assertEquals(2, MediaLanguage.preferredIndex("en-GB", listOf("en-US", "fr", "en-GB")))
        assertEquals(1, MediaLanguage.preferredIndex("en_GB", listOf("fr", "en-US")))
        assertEquals(1, MediaLanguage.preferredIndex("fr", listOf("eng", "fre")))
        assertEquals(0, MediaLanguage.preferredIndex("de", listOf("ger")))
        assertNull(MediaLanguage.preferredIndex("es", listOf("fr", "en")))
        assertNull(MediaLanguage.preferredIndex("en", emptyList()))
        assertNull(MediaLanguage.preferredIndex(null, listOf("en")))
        assertNull(MediaLanguage.preferredIndex("und", listOf("und")))
        assertNull(MediaLanguage.preferredIndex("en", listOf(null, "und")))
    }
}
