import Foundation

/// Compares names the way people number files: "2 Intro" before "10 Outro", ignoring case.
/// Hand-written so the order is identical on macOS and Linux.
func naturalLess(_ lhs: String, _ rhs: String) -> Bool {
    naturalCompare(lhs, rhs) == .orderedAscending
}

func naturalCompare(_ lhs: String, _ rhs: String) -> ComparisonResult {
    var left = Substring(lhs.lowercased()), right = Substring(rhs.lowercased())
    while let l = left.first, let r = right.first {
        if l.isASCIIDigit && r.isASCIIDigit {
            let leftDigits = left.prefix(while: \.isASCIIDigit), rightDigits = right.prefix(while: \.isASCIIDigit)
            let leftNumber = leftDigits.drop { $0 == "0" }, rightNumber = rightDigits.drop { $0 == "0" }
            if leftNumber.count != rightNumber.count {
                return leftNumber.count < rightNumber.count ? .orderedAscending : .orderedDescending
            }
            if leftNumber != rightNumber { return leftNumber < rightNumber ? .orderedAscending : .orderedDescending }
            left = left.dropFirst(leftDigits.count)
            right = right.dropFirst(rightDigits.count)
        } else {
            if l != r { return l < r ? .orderedAscending : .orderedDescending }
            left = left.dropFirst()
            right = right.dropFirst()
        }
    }
    if left.isEmpty && right.isEmpty { return lhs < rhs ? .orderedAscending : (lhs == rhs ? .orderedSame : .orderedDescending) }
    return left.isEmpty ? .orderedAscending : .orderedDescending
}

private extension Character {
    var isASCIIDigit: Bool { isASCII && isNumber }
}

/// Where a video belongs: each top-level folder of a video library is a group, with deeper
/// subfolders merged into it. Videos directly in a library folder form a group named after the library.
struct VideoGroupPlacement: Equatable {
    var name: String
    /// Absolute folder path of the group; its identity across syncs.
    var path: String
    /// The video's path below the group folder, e.g. "Sub Folder/01 Intro.mp4".
    var relativePath: String
}

func videoGroupPlacement(path: String, library: ProviderLibrary) -> VideoGroupPlacement? {
    let locations = library.locations
        .map { $0.hasSuffix("/") ? String($0.dropLast()) : $0 }
        .filter { path.hasPrefix($0 + "/") }
        .sorted { $0.count > $1.count }
    guard let location = locations.first else { return nil }
    let components = path.dropFirst(location.count + 1).split(separator: "/", omittingEmptySubsequences: true)
    guard let file = components.last else { return nil }
    if components.count == 1 {
        let name = library.locations.count == 1 ? library.name : (location as NSString).lastPathComponent
        return VideoGroupPlacement(name: name, path: location, relativePath: String(file))
    }
    let folder = String(components[0])
    return VideoGroupPlacement(name: folder, path: location + "/" + folder,
                               relativePath: components.dropFirst().joined(separator: "/"))
}

/// Filename order within a group, falling back to the subfolder path for identical names.
func videoGroupOrder(_ relativePaths: [String]) -> [String] {
    relativePaths.sorted { lhs, rhs in
        let order = naturalCompare((lhs as NSString).lastPathComponent, (rhs as NSString).lastPathComponent)
        return order == .orderedSame ? naturalLess(lhs, rhs) : order == .orderedAscending
    }
}
