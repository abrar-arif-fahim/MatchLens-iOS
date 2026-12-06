import Foundation

// Optional paths allow the same actual model initializers to check selected
// public Firestore read-back fields and prepared CC0 batches entirely offline.
@main
struct CatalogContractTests {
    static func main() throws {
        var players = 0, teams = 0
        for path in CommandLine.arguments.dropFirst() {
            let data = try Data(contentsOf: URL(fileURLWithPath: path))
            let root = try JSONSerialization.jsonObject(with: data) as! [String: Any]
            var seen = Set<String>()
            for row in root["players"] as? [[String: Any]] ?? [] {
                let id = row["documentId"] as! String
                precondition(seen.insert(id).inserted)
                let player = try PlayerRecord(id: id, data: row)
                precondition(!ClientPresentation.normalized(player.name).isEmpty)
                precondition(player.nationality == row["nationality"] as! String)
                precondition(player.position == row["position"] as! String)
                precondition(!player.displayPosition.isEmpty)
                players += 1
            }
            for row in root["teams"] as? [[String: Any]] ?? [] {
                let id = (row["documentId"] ?? row["teamId"]) as! String
                precondition(seen.insert("team:" + id).inserted)
                let team = try TeamRecord(id: id, data: row)
                precondition(!ClientPresentation.normalized(team.name + " " + team.shortName).isEmpty)
                teams += 1
            }
        }
        let base: [String: Any] = ["wikidataId": "Q900001", "name": "Fictional Player",
            "dateOfBirth": "1990-01-02", "nationality": "Fictional A; Fictional B", "source": "Wikidata"]
        for position in ["10", "wing half", "centerhalf", "forward; 10"] {
            var row = base; row["position"] = position
            let player = try PlayerRecord(id: "wikidata_Q900001", data: row)
            precondition(player.position == position) // Source is never overwritten.
            precondition(player.displayPosition == "Position unavailable — source review required")
        }
        for position in ["forward", "midfielder; winger", "full-back", "goalkeeper"] {
            var row = base; row["position"] = position
            let player = try PlayerRecord(id: "wikidata_Q900001", data: row)
            precondition(player.displayPosition == position)
        }
        print("Catalog decoding passed: \(teams) team records, \(players) player records; raw-source and display fallback checks passed. No Firebase calls.")
    }
}
