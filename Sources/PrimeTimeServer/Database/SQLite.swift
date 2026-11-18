import CSQLite
import Foundation

struct SQLiteError: Error, CustomStringConvertible {
    let code: Int32
    let message: String
    var description: String { "SQLite error \(code): \(message)" }
}

enum SQLValue: Sendable, Equatable {
    case null
    case integer(Int64)
    case real(Double)
    case text(String)
}

protocol SQLBindable {
    var sqlValue: SQLValue { get }
}

extension Int: SQLBindable { var sqlValue: SQLValue { .integer(Int64(self)) } }
extension Int64: SQLBindable { var sqlValue: SQLValue { .integer(self) } }
extension Double: SQLBindable { var sqlValue: SQLValue { .real(self) } }
extension String: SQLBindable { var sqlValue: SQLValue { .text(self) } }
extension Bool: SQLBindable { var sqlValue: SQLValue { .integer(self ? 1 : 0) } }
extension SQLValue: SQLBindable { var sqlValue: SQLValue { self } }
extension Optional: SQLBindable where Wrapped: SQLBindable {
    var sqlValue: SQLValue { self?.sqlValue ?? .null }
}

// SQLite copies bound text immediately with this destructor.
private let SQLITE_TRANSIENT = unsafeBitCast(-1, to: sqlite3_destructor_type.self)

/// One SQLite connection. All access is serialized by a lock, so a `Database` can be shared
/// between tasks; use `transaction` to group statements atomically.
final class Database: @unchecked Sendable {
    private let handle: OpaquePointer
    private let lock = NSRecursiveLock()
    var cachedRuleIndex: RuleIndex?

    init(path: String) throws {
        var db: OpaquePointer?
        let flags = SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_FULLMUTEX
        let status = sqlite3_open_v2(path, &db, flags, nil)
        guard status == SQLITE_OK, let db else {
            let message = db.map { String(cString: sqlite3_errmsg($0)) } ?? "cannot open database"
            sqlite3_close(db)
            throw SQLiteError(code: status, message: message)
        }
        handle = db
        sqlite3_busy_timeout(db, 5000)
        try execute("PRAGMA foreign_keys = ON")
        if path != ":memory:" { try execute("PRAGMA journal_mode = WAL") }
    }

    deinit { sqlite3_close_v2(handle) }

    func execute(_ sql: String) throws {
        try locked {
            defer { cachedRuleIndex = nil }
            var error: UnsafeMutablePointer<CChar>?
            let status = sqlite3_exec(handle, sql, nil, nil, &error)
            if status != SQLITE_OK {
                let message = error.map { String(cString: $0) } ?? "unknown error"
                sqlite3_free(error)
                throw SQLiteError(code: status, message: message)
            }
        }
    }

    /// Runs a statement that returns no rows.
    @discardableResult
    func run(_ sql: String, _ values: SQLBindable...) throws -> Int {
        try run(sql, values)
    }

    @discardableResult
    func run(_ sql: String, _ values: [SQLBindable]) throws -> Int {
        try locked {
            let statement = try prepare(sql, values)
            defer { sqlite3_finalize(statement) }
            let status = sqlite3_step(statement)
            guard status == SQLITE_DONE || status == SQLITE_ROW else { throw lastError(status) }
            let changed = Int(sqlite3_changes(handle))
            if changed > 0 { cachedRuleIndex = nil }
            return changed
        }
    }

    func query(_ sql: String, _ values: SQLBindable...) throws -> [Row] {
        try query(sql, values)
    }

    func query(_ sql: String, _ values: [SQLBindable]) throws -> [Row] {
        try locked {
            let statement = try prepare(sql, values)
            defer { sqlite3_finalize(statement) }
            var rows: [Row] = []
            while true {
                let status = sqlite3_step(statement)
                if status == SQLITE_DONE { break }
                guard status == SQLITE_ROW else { throw lastError(status) }
                rows.append(Row(statement: statement!))
            }
            return rows
        }
    }

    /// Insert and retrieve its ID under one lock acquisition.
    func insert(_ sql: String, _ values: SQLBindable...) throws -> Int64 {
        try withLock {
            try run(sql, values)
            return lastInsertRowID
        }
    }

    var lastInsertRowID: Int64 { locked { sqlite3_last_insert_rowid(handle) } }

    /// Runs `body` in an immediate transaction, rolling back if it throws.
    func transaction<T>(_ body: () throws -> T) throws -> T {
        try locked {
            try execute("BEGIN IMMEDIATE")
            do {
                let result = try body()
                try execute("COMMIT")
                return result
            } catch {
                try? execute("ROLLBACK")
                throw error
            }
        }
    }

    func withLock<T>(_ body: () throws -> T) rethrows -> T { try locked(body) }

    /// SQLite's backup API includes committed WAL pages and produces a standalone database.
    func snapshot(to path: String) throws {
        try locked {
            var target: OpaquePointer?
            guard sqlite3_open(path, &target) == SQLITE_OK, let target else { throw lastError(SQLITE_ERROR) }
            defer { sqlite3_close(target) }
            guard let backup = sqlite3_backup_init(target, "main", handle, "main") else { throw lastError(SQLITE_ERROR) }
            let status = sqlite3_backup_step(backup, -1)
            let finish = sqlite3_backup_finish(backup)
            guard status == SQLITE_DONE, finish == SQLITE_OK else { throw lastError(status) }
        }
    }

    private func locked<T>(_ body: () throws -> T) rethrows -> T {
        lock.lock()
        defer { lock.unlock() }
        return try body()
    }

    private func prepare(_ sql: String, _ values: [SQLBindable]) throws -> OpaquePointer? {
        var statement: OpaquePointer?
        let status = sqlite3_prepare_v2(handle, sql, -1, &statement, nil)
        guard status == SQLITE_OK else { throw lastError(status) }
        for (offset, value) in values.enumerated() {
            let index = Int32(offset + 1)
            let result: Int32
            switch value.sqlValue {
            case .null: result = sqlite3_bind_null(statement, index)
            case .integer(let int): result = sqlite3_bind_int64(statement, index, int)
            case .real(let double): result = sqlite3_bind_double(statement, index, double)
            case .text(let text): result = sqlite3_bind_text(statement, index, text, -1, SQLITE_TRANSIENT)
            }
            guard result == SQLITE_OK else {
                sqlite3_finalize(statement)
                throw lastError(result)
            }
        }
        return statement
    }

    private func lastError(_ status: Int32) -> SQLiteError {
        SQLiteError(code: status, message: String(cString: sqlite3_errmsg(handle)))
    }
}

/// A result row, copied out of the statement so it outlives it.
struct Row: Sendable {
    private let values: [String: SQLValue]

    fileprivate init(statement: OpaquePointer) {
        var values: [String: SQLValue] = [:]
        for column in 0..<sqlite3_column_count(statement) {
            let name = String(cString: sqlite3_column_name(statement, column))
            switch sqlite3_column_type(statement, column) {
            case SQLITE_INTEGER: values[name] = .integer(sqlite3_column_int64(statement, column))
            case SQLITE_FLOAT: values[name] = .real(sqlite3_column_double(statement, column))
            case SQLITE_TEXT: values[name] = .text(String(cString: sqlite3_column_text(statement, column)))
            default: values[name] = .null
            }
        }
        self.values = values
    }

    private init(values: [String: SQLValue]) { self.values = values }

    /// A copy with extra or replaced columns.
    func merging(_ extra: [String: SQLValue]) -> Row { Row(values: values.merging(extra) { $1 }) }

    subscript(_ column: String) -> SQLValue { values[column] ?? .null }

    func int(_ column: String) -> Int? {
        switch self[column] {
        case .integer(let value): Int(value)
        case .real(let value): Int(value)
        default: nil
        }
    }

    func int64(_ column: String) -> Int64? {
        if case .integer(let value) = self[column] { return value }
        return int(column).map(Int64.init)
    }

    func double(_ column: String) -> Double? {
        switch self[column] {
        case .integer(let value): Double(value)
        case .real(let value): value
        default: nil
        }
    }

    func string(_ column: String) -> String? {
        if case .text(let value) = self[column] { return value }
        return nil
    }

    func bool(_ column: String) -> Bool? { int(column).map { $0 != 0 } }
}
