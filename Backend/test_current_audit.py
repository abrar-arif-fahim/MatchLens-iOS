"""Offline regressions for the native/backend integration audit."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import firebase_test
import import_multiple_players
import import_team
import prepare_multiple_players
import prepare_multiple_teams
import preview_multiple_teams
from match_event_service import validate_event
from validate_match_schema import ValidationError, validate_match


BACKEND = Path(__file__).resolve().parent


class CurrentAuditTests(unittest.TestCase):
    def setUp(self):
        # A regression must never acquire credentials or reach a live service.
        for guard in (
            patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('No network')),
            patch('firebase_admin.initialize_app', side_effect=AssertionError('No credentials')),
            patch('firebase_admin.firestore.client', side_effect=AssertionError('No real database')),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        self.player = self.load('output/players_prepared.json')['players'][0]
        self.team = self.load('output/teams_prepared.json')['teams'][0]
        self.match = self.load('input/match_schema_test_cases.json')['matches'][0]

    @staticmethod
    def load(path):
        return json.loads((BACKEND / path).read_text(encoding='utf-8-sig'))

    def test_player_fields_reject_padded_values_before_import(self):
        for field in ('name', 'nationality', 'position'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                import_multiple_players.validate_player_records({
                    'players': [dict(self.player, **{field: ' ' + self.player[field] + ' '})],
                })

    def test_team_fields_reject_padding_and_placeholders(self):
        for field in ('name', 'shortName', 'country'):
            for invalid in (' ' + self.team[field] + ' ', 'unknown', 'not available'):
                with self.subTest(field=field, value=invalid), self.assertRaises(ValueError):
                    preview_multiple_teams.validate_team_records({'teams': [dict(self.team, **{field: invalid})]})

    def test_single_team_import_uses_the_same_text_policy(self):
        for invalid in (' BAR ', 'unknown', 'not available'):
            raw = json.dumps(dict(self.team, shortName=invalid))
            with self.subTest(value=invalid), patch.object(Path, 'open', return_value=io.StringIO(raw)):
                with self.assertRaises(ValueError):
                    import_team.load_team()

    def test_verified_reference_loader_rejects_padded_app_abbreviations(self):
        data = self.load('output/teams_verified.json')
        data['teams'][0]['shortName'] = ' BAR '
        with patch.object(Path, 'open', return_value=io.StringIO(json.dumps(data))):
            with self.assertRaises(ValueError):
                prepare_multiple_teams.load_verified_teams()

    def test_invalid_input_stops_before_firestore_setup(self):
        for module, root, row in (
            (import_multiple_players, 'players', dict(self.player, name=' Padded ')),
            (preview_multiple_teams, 'teams', dict(self.team, shortName=' BAR ')),
        ):
            with self.subTest(script=module.__name__), \
                    patch.object(Path, 'open', return_value=io.StringIO(json.dumps({root: [row]}))), \
                    patch.object(module, 'get_firestore_client') as client, redirect_stdout(io.StringIO()):
                self.assertEqual(module.main([]) if root == 'players' else module.main(), 1)
            client.assert_not_called()

    def test_scores_cannot_exceed_firestore_integer_range(self):
        for score in (2**63, 2**100):
            row = dict(self.match, homeScore=score, regularTimeHomeScore=score)
            with self.subTest(score=score), self.assertRaises(ValidationError):
                validate_match(row)

    def test_largest_firestore_score_remains_representable(self):
        row = dict(self.match, homeScore=2**63 - 1, regularTimeHomeScore=2**63 - 1)
        validate_match(row)  # Technical storage boundary, not a believable football result.

    def test_event_clock_cannot_exceed_firestore_integer_range(self):
        event = {'eventId': 'demo_event_regular_001__audit', 'matchId': self.match['matchId'],
                 'teamId': self.match['homeTeamId'], 'playerId': None, 'eventType': 'goal',
                 'matchMinute': 1, 'addedTime': None, 'label': 'Fictional audit event',
                 'isDemo': True, 'source': 'demo'}
        for field in ('matchMinute', 'addedTime'):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                validate_event(dict(event, **{field: 2**63}), self.match, {})

    def test_atomic_player_output_preserves_existing_file_on_interrupted_write(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'players.json'
            previous = b'{"players": []}\n'
            path.write_bytes(previous)

            def interrupted_dump(data, stream, **kwargs):
                stream.write('{"partial":')
                raise OSError('Fictional disk failure')

            with patch.object(prepare_multiple_players.json, 'dump', side_effect=interrupted_dump):
                with self.assertRaises(OSError):
                    prepare_multiple_players.save_json_atomic(path, {'players': [self.player]})
            self.assertEqual(path.read_bytes(), previous)
            self.assertEqual(list(Path(folder).glob('*.tmp')), [])

    def test_atomic_player_output_does_not_persist_non_json_numbers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'nested' / 'players.json'
            with self.assertRaises(ValueError):
                prepare_multiple_players.save_json_atomic(path, {'invalid': float('nan')})
            self.assertFalse(path.exists())
            self.assertEqual(list(path.parent.glob('*.tmp')), [])

    def test_atomic_player_output_preserves_existing_file_if_replace_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'players.json'
            path.write_text('older result', encoding='utf-8')
            with patch.object(Path, 'replace', side_effect=OSError('Fictional replace failure')):
                with self.assertRaises(OSError):
                    prepare_multiple_players.save_json_atomic(path, {'players': []})
            self.assertEqual(path.read_text(encoding='utf-8'), 'older result')
            self.assertEqual(list(Path(folder).glob('*.tmp')), [])

    def test_atomic_player_output_round_trips_unicode(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'nested' / 'players.json'
            data = {'players': [{'name': 'Fictional M\u00fcnchen player'}]}
            prepare_multiple_players.save_json_atomic(path, data)
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), data)

    def test_firestore_smoke_test_hides_unexpected_private_values(self):
        document = Mock()
        document.get.return_value.exists = True
        document.get.return_value.to_dict.return_value = dict(
            self.player, name={'private_key': 'synthetic-private-value'},
            nationality='-----BEGIN PRIVATE KEY----- synthetic-private-value')
        db = Mock()
        db.collection.return_value.document.return_value = document
        output = io.StringIO()
        with patch.dict(os.environ, {'GOOGLE_APPLICATION_CREDENTIALS': 'fictional-not-read.json'}), \
                patch.object(Path, 'is_file', return_value=True), \
                patch.object(firebase_test.firebase_admin, 'get_app', return_value=Mock()), \
                patch.object(firebase_test.firestore, 'client', return_value=db), redirect_stdout(output):
            self.assertEqual(firebase_test.main(), 0)
        self.assertNotIn('synthetic-private-value', output.getvalue())
        self.assertNotIn('-----BEGIN', output.getvalue())
        self.assertIn('hidden', output.getvalue())
        self.assertEqual(set(document.get.call_args.kwargs['field_paths']), set(import_multiple_players.FIELDS))


if __name__ == '__main__':
    unittest.main()
