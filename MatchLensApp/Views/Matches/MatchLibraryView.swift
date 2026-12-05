import SwiftUI

struct MatchLibraryView: View {
    @EnvironmentObject private var app: AppStore
    @State private var searchText = ""
    @State private var selectedFilter: LibraryFilter = .all
    @State private var selectedCompetition: FootballCompetition? = nil
    @State private var selectedSeason = "2026"
    private var filtered: [MatchCard] {
        let needle = ClientPresentation.normalized(searchText)
        return app.matches.filter { card in
            let text = ClientPresentation.normalized(card.title + " " + card.competition.name)
            let competitionMatches = selectedCompetition == nil || card.match.sourceCompetitionId == selectedCompetition?.rawValue
            let seasonMatches = selectedCompetition == nil || card.match.season == selectedSeason
            return competitionMatches && seasonMatches && (needle.isEmpty || text.contains(needle)) &&
                (selectedFilter == .all || (selectedFilter == .recent && ClientPresentation.isRecent(card.match)) ||
                 (selectedFilter == .league && card.competition.kind == "domesticLeague") ||
                 (selectedFilter == .worldCup && card.match.sourceCompetitionId == FootballCompetition.worldCup.rawValue))
        }
    }
    var body: some View {
        NavigationStack {
            ZStack {
                MatchLensStyle.background.ignoresSafeArea()
                ScrollView {
                    VStack(alignment: .leading, spacing: 18) {
                        Text("Match Library").font(.system(size: 28, weight: .bold))
                        Text("Men's Big Five leagues · World Cup history").font(.caption).foregroundStyle(MatchLensStyle.secondary)
                        Picker("Competition", selection: $selectedCompetition) {
                            Text("All selected competitions").tag(FootballCompetition?.none)
                            ForEach(FootballCompetition.allCases) { competition in
                                Text(competition.title).tag(Optional(competition))
                            }
                        }.tint(MatchLensStyle.blue)
                        if let selectedCompetition {
                            Picker("Provider season", selection: $selectedSeason) {
                                ForEach(selectedCompetition.seasons, id: \.self) { season in
                                    Text(season).tag(season)
                                }
                            }.pickerStyle(.segmented)
                            if !app.competitionAvailable(selectedCompetition) {
                                DataNotice(title: "Competition needs verification", message: "No reviewed internal competition mapping is available. This choice does not claim season access or published data.")
                            }
                            if selectedCompetition == .worldCup {
                                Text("Historical senior national-team editions. Completed fixtures are not a live or upcoming feed.")
                                    .font(.caption).foregroundStyle(MatchLensStyle.secondary)
                            }
                        }
                        HStack {
                            Image(systemName: "magnifyingglass")
                            TextField("Search loaded teams or matches", text: $searchText)
                                .textInputAutocapitalization(.never).autocorrectionDisabled()
                        }.padding(16).background(MatchLensStyle.card).clipShape(RoundedRectangle(cornerRadius: 17))
                        HStack {
                            ForEach(LibraryFilter.allCases) { filter in
                                Button { selectedFilter = filter } label: {
                                    Text(filter.rawValue).font(.system(size: 11, weight: .bold))
                                        .frame(maxWidth: .infinity, minHeight: 44)
                                        .background(selectedFilter == filter ? MatchLensStyle.blue : MatchLensStyle.card)
                                        .clipShape(Capsule())
                                }.buttonStyle(.plain)
                            }
                        }
                        NavigationLink("Search players and teams") { CatalogView() }
                        if app.matchesLoading { ProgressView("Loading…").tint(.white) }
                        if let error = app.matchesError {
                            DataNotice(title: "Could not load matches", message: error)
                            Button("Retry") { Task { await app.loadMatches(reset: true) } }
                        } else if filtered.isEmpty && !app.matchesLoading {
                            DataNotice(title: "No matches found", message: app.matchesCursor == nil ? "No matching published data is available." : "No match in the loaded pages. Load more to continue searching.")
                        }
                        ForEach(filtered) { card in
                            NavigationLink { MatchDetailView(matchID: card.id) } label: { MatchCardRow(card: card) }.buttonStyle(.plain)
                        }
                        if app.matchesCursor != nil {
                            Button("Load more matches") { Task { await app.loadMatches(more: true) } }.disabled(app.matchesLoading)
                        }
                        Text("Filters cover loaded pages only. Domestic leagues use provider season 2026; World Cup history uses editions 2022 and 2026. A season token does not determine the kickoff calendar year. Recent covers the past 30 days. Times are UTC.")
                            .font(.caption).foregroundStyle(MatchLensStyle.secondary)
                    }
                    .foregroundStyle(MatchLensStyle.primary).frame(maxWidth: 440, alignment: .leading).padding(22).frame(maxWidth: .infinity)
                }
                .refreshable { await app.loadMatches(reset: true) }
                .scrollDismissesKeyboard(.interactively)
            }
            .toolbar(.hidden, for: .navigationBar)
        }
        .tint(MatchLensStyle.blue)
        .onChange(of: selectedCompetition) { _, selection in
            if let selection, !selection.seasons.contains(selectedSeason) { selectedSeason = selection.seasons.last ?? "2026" }
        }
        .task { await app.loadMatches() }
    }
}
private enum LibraryFilter: String, CaseIterable, Identifiable {
    case all = "All", league = "League", worldCup = "World Cup", recent = "Recent"
    var id: String { rawValue }
}
#Preview { MatchLibraryView().environmentObject(AppStore()) }
