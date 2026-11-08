package com.andrewkfb.primetime.core

import java.util.Locale

/** A language survives a handoff; a stream's group or track index does not. */
object MediaLanguage {
    fun preferredIndex(language: String?, available: List<String?>): Int? {
        val root = language?.let(::root) ?: return null
        val tag = language.replace('_', '-').lowercase(Locale.ROOT)
        return available.indexOfFirst { it?.replace('_', '-')?.lowercase(Locale.ROOT) == tag }.takeIf { it >= 0 }
            ?: available.indexOfFirst { it?.let(::root) == root }.takeIf { it >= 0 }
    }
    private fun root(tag: String): String? {
        val code = tag.replace('_', '-').substringBefore('-').lowercase(Locale.ROOT)
        if (code.isEmpty() || code in listOf("und", "zxx")) return null
        val aliases = mapOf("fre" to "fra", "ger" to "deu", "chi" to "zho", "dut" to "nld", "cze" to "ces", "gre" to "ell",
            "rum" to "ron", "wel" to "cym", "slo" to "slk", "alb" to "sqi", "arm" to "hye", "baq" to "eus",
            "bur" to "mya", "geo" to "kat", "ice" to "isl", "mac" to "mkd", "may" to "msa", "per" to "fas", "tib" to "bod")
        return aliases[code] ?: runCatching { Locale.forLanguageTag(code).isO3Language }.getOrNull()?.takeIf { it.isNotEmpty() } ?: code
    }
}
