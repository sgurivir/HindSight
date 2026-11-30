import Foundation
import UIKit

/// Session holds the user's authentication and profile state.
class Session {

    static let sessionTokenKey = "sessionToken"

    var authToken: String?
    var durationSeconds: Double = 0
    var email: String = ""
    var statusLabel: UILabel?
    var statusText: String = ""

    // MARK: - contract_mismatch: nil written, force-unwrapped by reader

    func logout() {
        self.authToken = nil
        // SEEDED: contract_mismatch -- writes nil to a property that sendRequest() force-unwraps
    }

    func sendRequest() {
        let header = self.authToken!
        print(header)
    }

    // CONTROL: contract_mismatch -- same nil write, but the reader checks first
    func sendRequestSafely() {
        if let token = self.authToken {
            print(token)
        }
    }

    // MARK: - lossy_conversion: milliseconds written, seconds assumed

    func setDurationFromServer(ms: Int) {
        self.durationSeconds = Double(ms)
        // SEEDED: lossy_conversion -- stores milliseconds directly; durationSeconds is read as seconds elsewhere
    }

    // CONTROL: lossy_conversion -- converts to seconds before storing
    func setDurationFromServerCorrectly(ms: Int) {
        self.durationSeconds = Double(ms) / 1000.0
    }

    func minutesElapsed() -> Double {
        return self.durationSeconds / 60
        // assumes durationSeconds is already in seconds, which setDurationFromServer() violates
    }

    // MARK: - inconsistent_handling: email normalized on one path only

    func setEmailFromImport(_ raw: String) {
        self.email = raw
        // SEEDED: inconsistent_handling -- stores the raw value; setEmailFromSignup normalizes the same field
    }

    // CONTROL: inconsistent_handling -- same normalization as every other path
    func setEmailFromSignup(_ raw: String) {
        self.email = raw.trimmingCharacters(in: .whitespaces).lowercased()
    }

    func matchesStoredEmail(_ candidate: String) -> Bool {
        return self.email == candidate.lowercased().trimmingCharacters(in: .whitespaces)
        // assumes self.email was already normalized when stored, which setEmailFromImport() violates
    }

    // MARK: - concurrency: UI state written off the main thread

    func refreshStatusInBackground() {
        DispatchQueue.global().async {
            self.statusText = "Refreshed"
            self.statusLabel!.text = self.statusText
            // SEEDED: concurrency -- UI-bound property written from a background queue
        }
    }

    // CONTROL: concurrency -- hops back to the main thread before touching UI
    func refreshStatusInBackgroundSafely() {
        DispatchQueue.global().async {
            DispatchQueue.main.async {
                self.statusText = "Refreshed"
                self.statusLabel!.text = self.statusText
            }
        }
    }

    // MARK: - persisted key and notification access (not a seeded bug; exercised by the fixture test)

    func persistToken(_ token: String) {
        self.authToken = token
        UserDefaults.standard.set(token, forKey: Session.sessionTokenKey)
    }

    func loadToken() {
        self.authToken = UserDefaults.standard.string(forKey: Session.sessionTokenKey)
    }

    func notifyExpired() {
        NotificationCenter.default.post(name: Notification.Name("SessionDidExpire"), object: self)
    }

    func observeExpired() {
        NotificationCenter.default.addObserver(self, selector: #selector(handleExpiry), name: Notification.Name("SessionDidExpire"), object: nil)
    }

    @objc func handleExpiry() {
        self.authToken = nil
    }
}
