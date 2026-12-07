"""Fictional quality and edition tests. No network or production data used."""
import unittest
import json
import tempfile
from pathlib import Path
from catalog_quality import position_issue, display_position, checked_position
from catalog_seasons import edition_participants
from prepare_multiple_players import english_label, readable_claims
from test_football_catalog import FakeClient, entity, claim, reference
from validate_match_schema import ValidationError
from preview_catalog_expansion import load_batches, save_creation_chunks
from football_identity_sync import build_sync_plan
from sync_wikidata_identities import load_records
from audit_catalog_quality import quality_report
from discover_football_catalog import relationship, query_page
from prepare_catalog_batch import review_candidate_labels, prepared_rows
from catalog_quality import checked_citizenship, nationality_issue
from review_catalog_imports import reviewed_citizenship_correction, audit_player, audit_affiliations


class CatalogQualityTests(unittest.TestCase):
    def test_numeric_and_historical_terms_are_not_modern_position_guesses(self):
        for value in ("10", "wing half", "centerhalf", "forward; 10", "", None):
            self.assertIsNotNone(position_issue(value))
            self.assertIn("unavailable", display_position(value))
        for value in ("forward", "midfielder; winger", "full-back", "goalkeeper"):
            self.assertIsNone(position_issue(value))
            self.assertEqual(display_position(value),value)

    def test_bad_source_target_is_rejected_without_changing_original_claim(self):
        player=entity("Q301","Fictional Player",{"P413":[claim({"id":"Q900"})]})
        with self.assertRaises(ValidationError):
            checked_position(player,lambda key:entity(key,"10"))
        self.assertEqual(player["claims"]["P413"][0]["mainsnak"]["datavalue"]["value"]["id"],"Q900")

    def test_legacy_preparation_reuses_position_checks_without_network(self):
        client=FakeClient(); player=client.entities['Q301']
        self.assertEqual(readable_claims(player,'P413',client.entities),'forward')
        client.entities['Q4']['labels']['en']['value']='10'
        with self.assertRaises(ValueError):readable_claims(player,'P413',client.entities)

    def test_language_neutral_proper_name_is_used_without_translation(self):
        self.assertEqual(english_label({"labels":{"mul":{"value":"Fictional FC"}}}),"Fictional FC")
        self.assertEqual(english_label({"labels":{"en":{"value":"English"},"mul":{"value":"Neutral"}}}),"English")

    def test_participation_requires_selected_edition_parent_and_explicit_team(self):
        client=FakeClient(); season=entity("Q701","2026–27 La Liga",{
            "P3450":[claim({"id":"Q100"})],"P31":[claim({"id":"Q702"})],"P1923":[claim({"id":"Q201"})]})
        client.entities["Q702"]=entity("Q702","sports season")
        links=edition_participants(client,"laLiga",season,reference())
        self.assertEqual(links[0]["subjectId"],"wikidata_Q201")
        season["claims"].pop("P1923")
        with self.assertRaises(ValidationError):edition_participants(client,"laLiga",season,reference())
        season["labels"]["en"]["value"]="2025–26 La Liga"
        with self.assertRaises(ValidationError):edition_participants(client,"laLiga",season,reference())

    def test_wrong_parent_league_cannot_be_approved_by_matching_name(self):
        season=entity("Q701","2026–27 La Liga",{"P3450":[claim({"id":"Q999"})]})
        with self.assertRaises(ValidationError):edition_participants(FakeClient(),"laLiga",season,reference())

    def test_create_chunks_are_at_most_100_and_exclude_updates_and_matches(self):
        rows=[{"documentId":"wikidata_Q"+str(1000+i),"wikidataId":"Q"+str(1000+i),
               "name":"Fictional Player "+str(i),"dateOfBirth":"1990-01-02", "nationality":"Fictional Country",
               "position":"forward","source":"Wikidata"} for i in range(203)]
        current={rows[0]["documentId"]:{k:v for k,v in rows[0].items() if k!="documentId"},
                 rows[1]["documentId"]:{"name":"Changed fictional source"}}
        plan=build_sync_plan("players",rows,current)
        with tempfile.TemporaryDirectory() as directory:
            paths=save_creation_chunks(directory,"players",rows,plan)
            lengths=[len(json.loads(Path(p).read_text())["players"]) for p in paths]
            self.assertEqual(lengths,[100,100,1])
            self.assertEqual(plan["counts"],{"CREATE":201,"UPDATE":1,"NO CHANGE":1})
            save_creation_chunks(directory,"players",rows[:1],build_sync_plan("players",rows[:1],{}))
            self.assertEqual(len(list(Path(directory).glob("players_create_*.json"))),1)

    def test_bad_positions_are_rejected_before_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            team={"teamId":"wikidata_Q201","wikidataId":"Q201","name":"Fictional FC",
                  "shortName":"FCT","country":"Fictional Country","source":"Wikidata"}
            player={"documentId":"wikidata_Q301","wikidataId":"Q301","name":"Fictional Player",
                    "dateOfBirth":"1990-01-02","nationality":"Fictional Country","position":"10","source":"Wikidata"}
            (root/'teams_prepared.json').write_text(json.dumps({"teams":[team]}))
            (root/'players_prepared.json').write_text(json.dumps({"players":[player]}))
            with self.assertRaises(ValidationError):load_batches(root)
            with self.assertRaises(ValidationError):load_records(root/'players_prepared.json','players')

    def test_quality_report_does_not_invent_a_stored_replacement_or_sporting_nation(self):
        row={"documentId":"wikidata_Q301","wikidataId":"Q301","name":"Fictional Player",
             "position":"10","nationality":"Fictional A; Fictional B"}
        report=quality_report([row],{})
        self.assertIsNone(report["positionReviews"][0]["proposedStoredCorrection"])
        self.assertFalse(report["positionReviews"][0]["correctionImportReady"])
        self.assertEqual(row["position"],"10")
        self.assertIn("P27",report["nationalityMeaning"])

    def test_year_only_affiliation_date_is_preserved_without_inventing_a_day(self):
        client=FakeClient(); player=client.entities['Q301']
        value=player['claims']['P54'][0]['qualifiers']['P580'][0]['datavalue']['value']
        value['precision']=9;value['time']='+2026-00-00T00:00:00Z'
        link=relationship(player,'P54','Q201',reference())[0]
        self.assertIsNone(link['startDate'])
        self.assertEqual(link['dateEvidence']['startDate'][0]['precision'],9)
        self.assertEqual(link['dateEvidence']['startDate'][0]['time'],'+2026-00-00T00:00:00Z')

    def test_world_cup_participants_are_not_limited_to_preferred_medalists(self):
        client=FakeClient(); normal=claim({'id':'Q201'}); preferred=claim({'id':'Q202'});preferred['rank']='preferred'
        client.entities['Q100']['claims']['P1923']=[normal,preferred]
        ref=dict(reference('worldCup2022'),expectedCompetitionName='2022 FIFA World Cup')
        self.assertEqual(query_page(client,ref,limit=20)['ids'],['Q201','Q202'])

    def test_suspicious_canonical_name_is_held_without_replacing_it_with_alias(self):
        row={'name':'Different Fictional Name','position':'forward'}
        state={'players':{'Q301':row},'review':{}}
        e=entity('Q301','Different Fictional Name');e['aliases']={'en':[{'value':'Fictional Player'}]}
        review_candidate_labels(state,[{'kind':'players','name':'Fictional Player'}],{'Q301':e})
        self.assertEqual(prepared_rows(state,'players'),[])
        self.assertEqual(row['name'],'Different Fictional Name')

    def test_citizenship_rejects_taxon_even_if_its_label_looks_like_a_country(self):
        player=entity('Q301','Fictional Player',{'P27':[claim({'id':'Q900'})]})
        nodes={'Q900':entity('Q900','Fictional Country',{'P31':[claim({'id':'Q901'})]}), 'Q901':entity('Q901','taxon')}
        with self.assertRaises(ValidationError):checked_citizenship(player,nodes.__getitem__)
        self.assertIsNotNone(nationality_issue('Canda'))
        self.assertIsNone(nationality_issue('Canada'))  # No guessed Canda/Canada substitution.

    def test_country_requires_non_deprecated_country_classification(self):
        client=FakeClient(); player=client.entities['Q301']
        self.assertEqual(checked_citizenship(player,client.get_entity),'Spain')
        client.entities['Q99']['claims']['P31'][0]['rank']='deprecated'
        with self.assertRaises(ValidationError):checked_citizenship(player,client.get_entity)

    def test_old_noncountry_payload_is_blocked_by_importer(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'players.json'
            row={'documentId':'wikidata_Q301','wikidataId':'Q301','name':'Fictional Player',
                 'dateOfBirth':'1990-01-02','nationality':'Canda','position':'forward','source':'Wikidata'}
            path.write_text(json.dumps({'players':[row]}))
            with self.assertRaises(ValidationError):load_records(path,'players')

    def test_missing_citizenship_is_not_accepted_as_an_empty_country(self):
        with self.assertRaises(ValueError):
            checked_citizenship(entity('Q301', 'Fictional Player'), FakeClient().get_entity)

    def test_player_audit_accepts_football_occupation_without_fetching_unrelated_roles(self):
        client=FakeClient()
        client.entities['Q301']['claims']['P106'].append(claim({'id':'Q999999'}))
        getter=client.get_entity
        def guarded(key):
            self.assertNotEqual(key,'Q999999')
            return getter(key)
        client.get_entity=guarded
        row={'documentId':'wikidata_Q301','wikidataId':'Q301','name':'Fictional Player',
             'dateOfBirth':'1990-01-02','nationality':'Spain','position':'forward','source':'Wikidata'}
        self.assertEqual(audit_player(row,client)['issues'],[])

    def test_affiliation_audit_preserves_history_without_claiming_a_current_roster(self):
        player=FakeClient().entities['Q301']
        rows=audit_affiliations(player,'2028-01-01')
        self.assertEqual(rows[0]['auditStatus'],'HISTORICAL_ENDED')
        self.assertFalse(rows[0]['currentRosterVerified'])
        player['claims']['P54'][0]['qualifiers'].pop('P582')
        rows=audit_affiliations(player,'2028-01-01')
        self.assertEqual(rows[0]['auditStatus'],'CURRENT_AFFILIATION_NOT_ESTABLISHED')
        self.assertIsNone(rows[0]['endDate'])

    def test_reviewed_correction_is_nationality_only_and_identity_bound(self):
        client=FakeClient(); raw={'documentId':'wikidata_Q301','wikidataId':'Q301','name':'Fictional Player',
                 'dateOfBirth':'1990-01-02','nationality':'Canda','position':'forward','source':'Wikidata'}
        source=client.entities['Q301']
        prior={'id':'Q301','revision':123,'labels':source['labels'],'P27':source['claims']['P27'],'P569':source['claims']['P569']}
        proposed=reviewed_citizenship_correction(raw,prior,client.get_entity)
        self.assertEqual([key for key in raw if raw[key]!=proposed[key]],['nationality'])
        self.assertEqual(raw['nationality'],'Canda')
        mismatched=dict(prior, P569=[claim({'time':'+1991-01-02T00:00:00Z','precision':11,
                                         'calendarmodel':'http://www.wikidata.org/entity/Q1985727'})])
        with self.assertRaises(ValueError):reviewed_citizenship_correction(raw,mismatched,client.get_entity)
        prior['id']='Q999'
        with self.assertRaises(ValidationError):reviewed_citizenship_correction(raw,prior,client.get_entity)


if __name__=="__main__":unittest.main()
