// Loopback-only emulator tests. Never connect this file to a real project.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, before, beforeEach, test } from "node:test";
import { initializeTestEnvironment, assertFails, assertSucceeds } from "@firebase/rules-unit-testing";
import {
  collection, collectionGroup, deleteDoc, deleteField, doc, getDoc, getDocs, limit, query,
  orderBy, documentId, runTransaction, serverTimestamp, setDoc, Timestamp, updateDoc, where,
} from "firebase/firestore";

const endpoint = process.env.FIRESTORE_EMULATOR_HOST ?? "";
if (!/^(127\.0\.0\.1|localhost):[0-9]+$/.test(endpoint)) {
  throw new Error("Tests require a loopback FIRESTORE_EMULATOR_HOST; all other destinations are forbidden.");
}
const [host, port] = endpoint.split(":");
let environment;
const alice = () => environment.authenticatedContext("test-alice").firestore();
const bob = () => environment.authenticatedContext("test-bob").firestore();
const guest = () => environment.unauthenticatedContext().firestore();
const profile = (uid = "test-alice") => ({
  uid, displayName: "Fictional Fan", schemaVersion: 1,
  createdAt: serverTimestamp(), updatedAt: serverTimestamp(),
});
const favorite = (targetType = "team", targetId = "wikidata_Q900001") => ({
  targetType, targetId, schemaVersion: 1, createdAt: serverTimestamp(),
});
const settings = () => ({
  favoriteTeamId: null, appearance: "system", scoreNotifications: false,
  highlightNotifications: false, schemaVersion: 1, updatedAt: serverTimestamp(),
});

before(async () => {
  environment = await initializeTestEnvironment({
    projectId: "demo-matchlens",
    firestore: { host, port: Number(port), rules: await readFile(new URL("../firestore.rules", import.meta.url), "utf8") },
  });
});
beforeEach(async () => {
  await environment.clearFirestore();
  await environment.withSecurityRulesDisabled(async (context) => {
    const db = context.firestore();
    // All records in this file are synthetic rule-test data, never provider data.
    await setDoc(doc(db, "teams/wikidata_Q900001"), { teamId: "wikidata_Q900001", name: "Fictional team" });
    await setDoc(doc(db, "players/wikidata_Q900001"), { wikidataId: "Q900001", name: "Fictional player" });
    await setDoc(doc(db, "matches/demo_rule_test"), { matchId: "demo_rule_test", isDemo: true });
    await setDoc(doc(db, "competitions/demo_competition_rule_test"), { name: "Fictional competition" });
    await setDoc(doc(db, "matchEvents/demo_event_rule_test__one"), { matchId: "demo_rule_test" });
    await setDoc(doc(db, "highlights/demo_highlight_rule_test__one"), {
      highlightId: "demo_highlight_rule_test__one", matchId: "demo_rule_test",
      rightsStatus: "unconfirmed", mediaReference: null,
    });
    await setDoc(doc(db, "highlights/demo_highlight_rule_test__blocked"), {
      highlightId: "demo_highlight_rule_test__blocked", rightsStatus: "authorized",
      mediaReference: "fictional_nonexistent_clip.mp4",
    });
  });
});
after(async () => { await environment?.cleanup(); });

test("catalog requires authentication, bounded lists and no client writes", async () => {
  await assertFails(getDoc(doc(guest(), "teams/wikidata_Q900001")));
  await assertSucceeds(getDoc(doc(alice(), "teams/wikidata_Q900001")));
  await assertFails(getDocs(collection(alice(), "players")));
  await assertSucceeds(getDocs(query(collection(alice(), "players"), limit(20))));
  await assertFails(getDocs(query(collection(alice(), "players"), limit(52))));
  for (const name of ["players", "teams", "competitions", "matches", "matchEvents", "highlights"]) {
    await assertFails(setDoc(doc(alice(), name, "forbidden"), { arbitrary: true }));
  }
});
test("profile provision and display-name edit use server timestamps", async () => {
  const reference = doc(alice(), "users/test-alice");
  await assertSucceeds(setDoc(reference, profile()));
  await assertSucceeds(updateDoc(reference, { displayName: "Updated fictional fan", updatedAt: serverTimestamp() }));
  await assertSucceeds(getDoc(reference));
});
test("profile ownership, UID and private-list access cannot be spoofed", async () => {
  await assertFails(setDoc(doc(alice(), "users/test-bob"), profile("test-bob")));
  await assertFails(setDoc(doc(alice(), "users/test-alice"), profile("test-bob")));
  await assertFails(getDoc(doc(bob(), "users/test-alice")));
  await assertFails(getDocs(query(collection(alice(), "users"), limit(20))));
  await assertFails(getDoc(doc(guest(), "users/test-alice")));
});
test("profile rejects protected fields, client clocks and deletion", async () => {
  const reference = doc(alice(), "users/test-alice");
  for (const extra of [{ role: "admin" }, { password: "fictional-invalid-field" }, { email: "test@example.invalid" }]) {
    await assertFails(setDoc(reference, { ...profile(), ...extra }));
  }
  await assertFails(setDoc(reference, { ...profile(), createdAt: Timestamp.fromMillis(0) }));
  await assertSucceeds(setDoc(reference, profile()));
  await assertFails(updateDoc(reference, { uid: "test-bob", updatedAt: serverTimestamp() }));
  await assertFails(updateDoc(reference, { createdAt: Timestamp.fromMillis(0), updatedAt: serverTimestamp() }));
  await assertFails(deleteDoc(reference));
});
test("settings validate types, allow existing team and remain owner-only", async () => {
  const reference = doc(alice(), "users/test-alice/settings/preferences");
  await assertSucceeds(setDoc(reference, settings()));
  await assertSucceeds(updateDoc(reference, { favoriteTeamId: "wikidata_Q900001", updatedAt: serverTimestamp() }));
  for (const change of [{ scoreNotifications: 1 }, { appearance: "automatic" }, { role: "admin" },
                        { favoriteTeamId: "wikidata_Q999999" }]) {
    await assertFails(updateDoc(reference, { ...change, updatedAt: serverTimestamp() }));
  }
  await assertFails(getDoc(doc(bob(), "users/test-alice/settings/preferences")));
  await assertFails(setDoc(doc(alice(), "users/test-alice/settings/other"), settings()));
});
test("favorites use deterministic IDs and require existing canonical targets", async () => {
  const reference = doc(alice(), "users/test-alice/favorites/team_wikidata_Q900001");
  await assertSucceeds(setDoc(reference, favorite()));
  await assertSucceeds(getDoc(reference));
  await assertFails(setDoc(doc(alice(), "users/test-alice/favorites/wrong"), favorite()));
  await assertFails(setDoc(doc(alice(), "users/test-alice/favorites/team_wikidata_Q999999"),
                          favorite("team", "wikidata_Q999999")));
  await assertFails(setDoc(doc(alice(), "users/test-alice/favorites/team_529"), favorite("team", "529")));
  await assertFails(updateDoc(reference, { targetId: "wikidata_Q999999" }));
});
test("favorites cannot be read, listed or mutated by another user", async () => {
  await assertSucceeds(setDoc(doc(alice(), "users/test-alice/favorites/team_wikidata_Q900001"), favorite()));
  const foreign = doc(bob(), "users/test-alice/favorites/team_wikidata_Q900001");
  await assertFails(getDoc(foreign));
  await assertFails(deleteDoc(foreign));
  await assertFails(getDocs(query(collection(bob(), "users/test-alice/favorites"), limit(20))));
  await assertFails(getDocs(query(collectionGroup(alice(), "favorites"), limit(20))));
});
test("stale favorites can be removed, and private lists require limits", async () => {
  const db = alice();
  const reference = doc(db, "users/test-alice/favorites/team_wikidata_Q900001");
  await assertSucceeds(setDoc(reference, favorite()));
  await environment.withSecurityRulesDisabled(async (context) => {
    await deleteDoc(doc(context.firestore(), "teams/wikidata_Q900001"));
  });
  await assertSucceeds(getDocs(query(collection(db, "users/test-alice/favorites"), limit(20))));
  await assertFails(getDocs(collection(db, "users/test-alice/favorites")));
  await assertSucceeds(deleteDoc(reference));
});
test("watchlist is match-only, immutable and scoped to its owner", async () => {
  const value = { matchId: "demo_rule_test", schemaVersion: 1, createdAt: serverTimestamp() };
  const reference = doc(alice(), "users/test-alice/watchlist/demo_rule_test");
  await assertSucceeds(setDoc(reference, value));
  await assertFails(setDoc(doc(alice(), "users/test-alice/watchlist/wrong"), value));
  await assertFails(updateDoc(reference, { matchId: "demo_missing" }));
  await assertFails(getDoc(doc(bob(), "users/test-alice/watchlist/demo_rule_test")));
  await assertSucceeds(deleteDoc(reference));
});
test("media stays blocked; metadata-only highlight queries need matching constraints", async () => {
  await assertSucceeds(getDoc(doc(alice(), "highlights/demo_highlight_rule_test__one")));
  await assertFails(getDoc(doc(alice(), "highlights/demo_highlight_rule_test__blocked")));
  await assertFails(getDocs(query(collection(alice(), "highlights"), limit(20))));
  await assertSucceeds(getDocs(query(collection(alice(), "highlights"),
    where("rightsStatus", "==", "unconfirmed"), where("mediaReference", "==", null), limit(20))));
  await assertSucceeds(setDoc(doc(alice(), "users/test-alice/favorites/highlight_demo_highlight_rule_test__one"),
                             favorite("highlight", "demo_highlight_rule_test__one")));
  await assertFails(setDoc(doc(alice(), "users/test-alice/favorites/highlight_demo_highlight_rule_test__blocked"),
                          favorite("highlight", "demo_highlight_rule_test__blocked")));
});
test("unknown collections and private descendants are denied", async () => {
  await assertFails(getDoc(doc(alice(), "credentials/anything")));
  await assertFails(setDoc(doc(alice(), "users/test-alice/private/anything"), { value: true }));
  await assertFails(getDoc(doc(alice(), "users/test-alice/private/anything")));
});

test("login can read its own missing profile and default settings", async () => {
  const db = alice();
  const user = await assertSucceeds(getDoc(doc(db, "users/test-alice")));
  const preferences = await assertSucceeds(getDoc(doc(db, "users/test-alice/settings/preferences")));
  assert.equal(user.exists(), false);
  assert.equal(preferences.exists(), false);
  await assertFails(getDoc(doc(bob(), "users/test-alice")));
  await assertFails(getDoc(doc(guest(), "users/test-alice/settings/preferences")));
});

test("profile recovery and later edits follow the Swift transaction field contract", async () => {
  const db = alice(), reference = doc(db, "users/test-alice");
  await assertSucceeds(runTransaction(db, async (transaction) => {
    const current = await transaction.get(reference);
    assert.equal(current.exists(), false);
    transaction.set(reference, profile());
  }));
  const created = (await getDoc(reference)).data();
  assert.equal(created.uid, "test-alice");
  assert.ok(created.createdAt instanceof Timestamp);
  await assertSucceeds(runTransaction(db, async (transaction) => {
    await transaction.get(reference);
    transaction.update(reference, { displayName: "Fictional edited name", updatedAt: serverTimestamp() });
  }));
  const edited = (await getDoc(reference)).data();
  assert.equal(edited.displayName, "Fictional edited name");
  assert.ok(edited.createdAt.isEqual(created.createdAt));
});

test("profile create and update reject invalid names, versions and extra authority", async () => {
  const reference = doc(alice(), "users/test-alice");
  for (const displayName of ["", " ", " padded", "padded ", "line\nbreak", "tab\tname", "a".repeat(81), 123, null]) {
    await assertFails(setDoc(reference, { ...profile(), displayName }));
  }
  for (const schemaVersion of [0, 2, 1.5, "1", null]) {
    await assertFails(setDoc(reference, { ...profile(), schemaVersion }));
  }
  for (const field of Object.keys(profile())) {
    const value = profile(); delete value[field];
    await assertFails(setDoc(reference, value));
  }
  await assertSucceeds(setDoc(reference, { ...profile(), displayName: "Ficción Fan" }));
  for (const change of [{ displayName: "" }, { displayName: "a".repeat(81) }, { role: "admin" },
                        { schemaVersion: 2 }, { updatedAt: Timestamp.fromMillis(0) }]) {
    await assertFails(updateDoc(reference, { updatedAt: serverTimestamp(), ...change }));
  }
});

test("another signed-in user and a guest cannot mutate existing profiles", async () => {
  await setDoc(doc(alice(), "users/test-alice"), profile());
  for (const db of [bob(), guest()]) {
    const reference = doc(db, "users/test-alice");
    await assertFails(setDoc(reference, profile()));
    await assertFails(updateDoc(reference, { displayName: "Attacker", updatedAt: serverTimestamp() }));
    await assertFails(deleteDoc(reference));
  }
  const claimedAdmin = environment.authenticatedContext("test-bob", { admin: true }).firestore();
  await assertFails(getDoc(doc(claimedAdmin, "users/test-alice")));
  await assertFails(setDoc(doc(claimedAdmin, "teams/forbidden"), { name: "Attacker" }));
});

test("settings creation and updates match the Swift transaction contract", async () => {
  const db = alice(), reference = doc(db, "users/test-alice/settings/preferences");
  await assertSucceeds(runTransaction(db, async (transaction) => {
    const current = await transaction.get(reference);
    assert.equal(current.exists(), false);
    const team = await transaction.get(doc(db, "teams/wikidata_Q900001"));
    assert.equal(team.exists(), true);
    transaction.set(reference, { ...settings(), favoriteTeamId: "wikidata_Q900001" });
  }));
  await assertSucceeds(updateDoc(reference, {
    appearance: "dark", scoreNotifications: true, favoriteTeamId: null, updatedAt: serverTimestamp(),
  }));
  assert.equal((await getDoc(reference)).data().scoreNotifications, true);
});

test("private settings reject cross-user writes, enumeration and malformed payloads", async () => {
  const path = "users/test-alice/settings/preferences";
  for (const db of [bob(), guest()]) {
    await assertFails(setDoc(doc(db, path), settings()));
  }
  const reference = doc(alice(), path);
  for (const field of Object.keys(settings())) {
    const value = settings(); delete value[field];
    await assertFails(setDoc(reference, value));
  }
  for (const change of [{ highlightNotifications: "true" }, { schemaVersion: "1" },
                        { updatedAt: Timestamp.fromMillis(0) }, { favoriteTeamId: 529 }, { appearance: null }]) {
    await assertFails(setDoc(reference, { ...settings(), ...change }));
  }
  await setDoc(reference, settings());
  for (const db of [bob(), guest()]) {
    await assertFails(updateDoc(doc(db, path), { appearance: "light", updatedAt: serverTimestamp() }));
    await assertFails(deleteDoc(doc(db, path)));
  }
  await assertFails(deleteDoc(reference));
  await assertFails(getDocs(query(collection(alice(), "users/test-alice/settings"), limit(21))));
  await assertFails(getDoc(doc(alice(), "users/test-alice/settings/unrecognized")));
});

test("every private saved path denies cross-user and guest access", async () => {
  for (const [path, value] of [
    ["favorites/team_wikidata_Q900001", favorite()],
    ["watchlist/demo_rule_test", { matchId: "demo_rule_test", schemaVersion: 1, createdAt: serverTimestamp() }],
  ]) {
    const fullPath = "users/test-alice/" + path;
    for (const db of [bob(), guest()]) await assertFails(setDoc(doc(db, fullPath), value));
    await setDoc(doc(alice(), fullPath), value);
    for (const db of [bob(), guest()]) {
      await assertFails(getDoc(doc(db, fullPath)));
      await assertFails(updateDoc(doc(db, fullPath), { schemaVersion: 1 }));
      await assertFails(deleteDoc(doc(db, fullPath)));
      await assertFails(getDocs(query(collection(db, "users/test-alice/" + path.split("/")[0]), limit(21))));
    }
  }
});

test("saved entries reject extra fields, wrong types and forged creation times", async () => {
  for (const [id, value] of [
    ["favorites/team_wikidata_Q900001", favorite()],
    ["watchlist/demo_rule_test", { matchId: "demo_rule_test", schemaVersion: 1, createdAt: serverTimestamp() }],
  ]) {
    const reference = doc(alice(), "users/test-alice/" + id);
    for (const change of [{ privateKey: "fictional-invalid-field" }, { createdAt: Timestamp.fromMillis(0) },
                          { schemaVersion: "1" }]) {
      await assertFails(setDoc(reference, { ...value, ...change }));
    }
    for (const field of Object.keys(value)) {
      const incomplete = { ...value }; delete incomplete[field];
      await assertFails(setDoc(reference, incomplete));
    }
  }
  await assertFails(setDoc(doc(alice(), "users/test-alice/watchlist/demo_missing"),
    { matchId: "demo_missing", schemaVersion: 1, createdAt: serverTimestamp() }));
  await assertFails(setDoc(doc(alice(), "users/test-alice/favorites/league_wikidata_Q900001"),
    favorite("league", "wikidata_Q900001")));
});

test("all supported favorite types and match watchlist work in client transactions", async () => {
  const db = alice();
  for (const [kind, target, catalog] of [
    ["team", "wikidata_Q900001", "teams"], ["player", "wikidata_Q900001", "players"],
    ["match", "demo_rule_test", "matches"], ["highlight", "demo_highlight_rule_test__one", "highlights"],
  ]) {
    const reference = doc(db, `users/test-alice/favorites/${kind}_${target}`);
    await assertSucceeds(runTransaction(db, async (transaction) => {
      await transaction.get(reference);
      await transaction.get(doc(db, catalog, target));
      if (kind === "highlight") await transaction.get(doc(db, "matches/demo_rule_test"));
      transaction.set(reference, favorite(kind, target));
    }));
    assert.equal((await getDoc(reference)).data().targetId, target);
  }
  const watch = doc(db, "users/test-alice/watchlist/demo_rule_test");
  await assertSucceeds(runTransaction(db, async (transaction) => {
    await transaction.get(watch);
    await transaction.get(doc(db, "matches/demo_rule_test"));
    transaction.set(watch, { matchId: "demo_rule_test", schemaVersion: 1, createdAt: serverTimestamp() });
  }));
  await assertSucceeds(getDocs(query(collection(db, "users/test-alice/watchlist"), orderBy(documentId()), limit(21))));
  await assertFails(getDocs(collection(db, "users/test-alice/watchlist")));
  await assertFails(getDocs(query(collection(db, "users/test-alice/watchlist"), limit(52))));
});

test("catalog read and write policy covers every actual application collection", async () => {
  for (const [catalog, id] of [
    ["players", "wikidata_Q900001"], ["teams", "wikidata_Q900001"],
    ["competitions", "demo_competition_rule_test"], ["matches", "demo_rule_test"],
    ["matchEvents", "demo_event_rule_test__one"], ["highlights", "demo_highlight_rule_test__one"],
  ]) {
    await assertSucceeds(getDoc(doc(alice(), catalog, id)));
    await assertFails(getDoc(doc(guest(), catalog, id)));
    await assertFails(updateDoc(doc(alice(), catalog, id), { name: "Attacker" }));
    await assertFails(deleteDoc(doc(alice(), catalog, id)));
    await assertFails(getDocs(query(collection(guest(), catalog), limit(21))));
    if (catalog !== "highlights") {
      await assertSucceeds(getDocs(query(collection(alice(), catalog), orderBy(documentId()), limit(21))));
      await assertFails(getDocs(collection(alice(), catalog)));
      await assertFails(getDocs(query(collection(alice(), catalog), limit(52))));
    }
  }
});

test("match-detail event and metadata highlight queries match the Swift filters", async () => {
  const db = alice();
  await assertSucceeds(getDocs(query(collection(db, "matchEvents"),
    where("matchId", "==", "demo_rule_test"), orderBy(documentId()), limit(21))));
  await assertSucceeds(getDocs(query(collection(db, "highlights"),
    where("matchId", "==", "demo_rule_test"), where("rightsStatus", "==", "unconfirmed"),
    where("mediaReference", "==", null), orderBy(documentId()), limit(21))));
  await assertFails(getDocs(query(collection(db, "highlights"),
    where("matchId", "==", "demo_rule_test"), where("rightsStatus", "==", "unconfirmed"), limit(21))));
});

test("home and team match-feed queries use allowed filters and lookahead limits", async () => {
  const db = alice();
  await environment.withSecurityRulesDisabled(async (context) => {
    // Fictional placeholder for the production feed query shape, not a real result.
    await setDoc(doc(context.firestore(), "matches/match_rule_query"), {
      isDemo: false, homeTeamId: "wikidata_Q900001", awayTeamId: "wikidata_Q900002",
      kickoffUtc: "2026-01-01T12:00:00Z",
    });
  });
  for (const side of [null, "homeTeamId", "awayTeamId"]) {
    const filters = [where("isDemo", "==", false)];
    if (side) filters.push(where(side, "==", side === "homeTeamId" ? "wikidata_Q900001" : "wikidata_Q900002"));
    const rows = await assertSucceeds(getDocs(query(collection(db, "matches"), ...filters,
      orderBy("kickoffUtc", "desc"), orderBy(documentId(), "desc"), limit(21))));
    assert.equal(rows.size, 1);
  }
});

test("updates cannot remove required private fields", async () => {
  const user = doc(alice(), "users/test-alice");
  const preferences = doc(alice(), "users/test-alice/settings/preferences");
  await setDoc(user, profile());
  await setDoc(preferences, settings());
  for (const [reference, value] of [[user, profile()], [preferences, settings()]]) {
    for (const field of Object.keys(value)) {
      await assertFails(updateDoc(reference, { updatedAt: serverTimestamp(), [field]: deleteField() }));
    }
  }
});
