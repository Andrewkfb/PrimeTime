import Foundation

/// Calendar-local identity used by every daily seed. Never use UTC formatting here.
func scheduleDay(_ time: Int, calendar: Calendar) -> String {
    let parts = calendar.dateComponents([.year, .month, .day], from: Date(timeIntervalSince1970: Double(time)))
    return String(format: "%04d-%02d-%02d", parts.year!, parts.month!, parts.day!)
}
