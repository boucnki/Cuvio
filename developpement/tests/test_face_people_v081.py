"""V0.8.1: faces grouped into people with face signatures (shots, re-entries)."""
import unittest

import numpy as np

from cuvio.engines.ai import face_blur as fb

rng = np.random.default_rng(7)
A = rng.normal(size=128)
B = rng.normal(size=128)


def sig(base):
    return list(base + rng.normal(scale=0.6, size=128))


def face(t, x, y=0.3, w=0.2):
    return fb.FaceSample(t, x, y, w, w * 1.3, 0.9)


class PeopleTests(unittest.TestCase):
    def test_shot_change_same_place_and_return(self):
        frames = []
        for i in range(30):          # A, 0-3 s
            frames.append((i * 100_000, [face(i * 100_000, 0.4)], [sig(A)]))
        for i in range(30, 60):      # B at the very same place, 3-6 s (camera turned)
            frames.append((i * 100_000, [face(i * 100_000, 0.4)], [sig(B)]))
        for i in range(90, 110):     # A again after a gap, elsewhere
            frames.append((i * 100_000, [face(i * 100_000, 0.1)], [sig(A)]))
        analysis = fb.FaceAnalysis(640, 360, 0, 11_000_000, 100_000, tuple(fb.build_tracks(frames)))
        people = analysis.persons()
        self.assertEqual(len(people), 2)
        self.assertEqual(len(analysis.tracks), 3)
        first = next(p for p in people if any(t.start_us == 0 for t in p.tracks))
        self.assertEqual(len(first.tracks), 2)  # A before and after
        self.assertEqual(analysis.main_person_id(), first.person_id)
        other = next(p for p in people if p is not first)
        self.assertEqual(analysis.default_selection(), other.track_ids)
        again = fb.FaceAnalysis.from_dict(analysis.to_dict())
        self.assertEqual([p.track_ids for p in again.persons()], [p.track_ids for p in people])

    def test_two_people_seen_together_never_merged(self):
        frames = [(i * 100_000, [face(i * 100_000, 0.1), face(i * 100_000, 0.6)], [sig(A), sig(A)])
                  for i in range(20)]
        analysis = fb.FaceAnalysis(640, 360, 0, 2_000_000, 100_000, tuple(fb.build_tracks(frames)))
        self.assertEqual(len(analysis.persons()), 2)

    def test_without_signatures_each_track_is_a_person(self):
        frames = [(i * 100_000, [face(i * 100_000, 0.4)]) for i in range(10)]
        frames += [(i * 100_000, [face(i * 100_000, 0.1)]) for i in range(40, 50)]
        analysis = fb.FaceAnalysis(640, 360, 0, 5_000_000, 100_000, tuple(fb.build_tracks(frames)))
        self.assertEqual(len(analysis.persons()), 2)

    def test_edge_face_blur_follows_motion(self):
        samples = tuple(fb.FaceSample(t * 100_000, 0.3 - t * 0.05, 0.3, 0.2, 0.3, 0.9) for t in range(4))
        window = fb.blur_window(fb.FaceTrack(1, samples, 1), 33_333)
        # After the last detection the window keeps moving left (face leaving).
        self.assertLess(window.xs[-1], window.xs[len(window.xs) // 2])


if __name__ == "__main__":
    unittest.main()
