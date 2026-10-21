// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "PrimeTime",
    platforms: [.macOS(.v14), .tvOS(.v17)],
    products: [
        .library(name: "PrimeTimeCore", targets: ["PrimeTimeCore"]),
        .executable(name: "PrimeTimeServer", targets: ["PrimeTimeServer"]),
    ],
    dependencies: [
        .package(url: "https://github.com/hummingbird-project/hummingbird.git", exact: "2.28.0"),
    ],
    targets: [
        .target(name: "PrimeTimeCore"),
        .target(name: "CSQLite", publicHeadersPath: "include", cSettings: [
            .define("SQLITE_THREADSAFE", to: "1"),
            .define("SQLITE_OMIT_LOAD_EXTENSION"),
        ]),
        .executableTarget(name: "PrimeTimeServer", dependencies: [
            "PrimeTimeCore", "CSQLite",
            .product(name: "Hummingbird", package: "hummingbird"),
        ]),
        .testTarget(name: "PrimeTimeCoreTests", dependencies: ["PrimeTimeCore"]),
        .testTarget(name: "PrimeTimeServerTests", dependencies: [
            "PrimeTimeServer",
            .product(name: "HummingbirdTesting", package: "hummingbird"),
        ]),
    ]
)
