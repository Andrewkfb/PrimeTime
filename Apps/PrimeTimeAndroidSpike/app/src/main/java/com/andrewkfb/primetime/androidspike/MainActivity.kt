package com.andrewkfb.primetime.androidspike

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.ui.PlayerView
import androidx.tv.material3.Button
import androidx.tv.material3.MaterialTheme
import androidx.tv.material3.Surface
import androidx.tv.material3.Text
import androidx.tv.material3.darkColorScheme

class MainActivity : ComponentActivity() {
    private lateinit var probe: PlaybackProbe

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        probe = PlaybackProbe(this)
        // Optional `adb shell am start --es SPIKE_URL_A …` prefill, the analogue of the tvOS
        // scheme's environment variables; typing URLs with a TV remote is slow.
        val urlA = intent.getStringExtra("SPIKE_URL_A").orEmpty()
        val urlB = intent.getStringExtra("SPIKE_URL_B").orEmpty()
        val offset = intent.getStringExtra("SPIKE_OFFSET") ?: "30"
        setContent {
            MaterialTheme(colorScheme = darkColorScheme()) {
                SpikeScreen(probe, urlA, urlB, offset)
            }
        }
    }

    override fun onStop() {
        super.onStop()
        probe.stop()
    }

    override fun onDestroy() {
        probe.release()
        super.onDestroy()
    }
}

@Composable
private fun SpikeScreen(probe: PlaybackProbe, initialA: String, initialB: String, initialOffset: String) {
    // remember, not rememberSaveable: credential-bearing URLs stay out of saved instance state.
    var urlA by remember { mutableStateOf(initialA) }
    var urlB by remember { mutableStateOf(initialB) }
    var offset by remember { mutableStateOf(initialOffset) }
    val primaryAction = remember { FocusRequester() }

    Surface(Modifier.fillMaxSize()) {
        Column(
            Modifier.padding(horizontal = 48.dp, vertical = 27.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text("PrimeTime · M0 playback probe (Media3)", style = MaterialTheme.typography.headlineSmall)
            Row(horizontalArrangement = Arrangement.spacedBy(32.dp)) {
                Column(Modifier.weight(1.4f), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    if (probe.running) {
                        AndroidView(
                            factory = { context ->
                                PlayerView(context).apply {
                                    useController = false
                                    keepScreenOn = true
                                    player = probe.player
                                }
                            },
                            onRelease = { it.player = null },
                            modifier = Modifier.fillMaxWidth().aspectRatio(16f / 9f),
                        )
                        Button(onClick = probe::stop, modifier = Modifier.focusRequester(primaryAction)) {
                            Text("Stop")
                        }
                    } else {
                        ProbeField("Direct-play URL A", urlA, secret = true) { urlA = it }
                        ProbeField("Direct-play URL B", urlB, secret = true) { urlB = it }
                        ProbeField("Start offset in seconds", offset, secret = false) { offset = it }
                        Button(
                            onClick = { probe.start(urlA, urlB, offset) },
                            modifier = Modifier.focusRequester(primaryAction),
                        ) {
                            Text("Play A → B")
                        }
                    }
                }
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(probe.status, style = MaterialTheme.typography.titleMedium)
                    Text(
                        probe.measurements.joinToString("\n"),
                        style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                    )
                    Text(
                        "Timings come from onRenderedFirstFrame and onMediaItemTransition callbacks: " +
                            "decoder/render proxies, not visible-gap measurements. Record visible and " +
                            "audible gaps separately on the TV.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }

    LaunchedEffect(probe.running) { primaryAction.requestFocus() }
}

@Composable
private fun ProbeField(label: String, value: String, secret: Boolean, onValueChange: (String) -> Unit) {
    var focused by remember { mutableStateOf(false) }
    val colors = MaterialTheme.colorScheme
    BasicTextField(
        value = value,
        onValueChange = onValueChange,
        singleLine = true,
        textStyle = MaterialTheme.typography.bodyLarge.copy(color = colors.onSurface),
        cursorBrush = SolidColor(colors.primary),
        visualTransformation = if (secret) PasswordVisualTransformation() else VisualTransformation.None,
        keyboardOptions = KeyboardOptions(
            autoCorrectEnabled = false,
            keyboardType = if (secret) KeyboardType.Password else KeyboardType.Decimal,
            imeAction = ImeAction.Next,
        ),
        modifier = Modifier
            .fillMaxWidth()
            .onFocusChanged { focused = it.isFocused }
            .border(2.dp, if (focused) colors.primary else colors.border, RoundedCornerShape(8.dp))
            .padding(horizontal = 16.dp, vertical = 10.dp),
        decorationBox = { innerTextField ->
            Column {
                Text(label, style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant)
                innerTextField()
            }
        },
    )
}
