from itertools import product

from zeeguu.core.exercises.practice_grid import CHOICES, PracticeGrid


def every_grid():
    for flags in product((True, False), repeat=len(CHOICES)):
        grid = PracticeGrid(*flags)
        if grid._has_one_of_each_pair():
            yield grid


def test_there_are_27_grids():
    assert len(list(every_grid())) == 27


def test_parse_canonicalizes_and_refuses_bad_grids():
    assert PracticeGrid.parse("type, words,understand,tap , words").serialize() == "words,understand,tap,type"
    assert PracticeGrid.parse("sentences,understand,tap").serialize() == "sentences,understand,tap"
    for bad in [None, "", " , ", "sentences,understand", "understand,tap", "sentences,tap", "sentences,understand,tap,bogus"]:
        assert PracticeGrid.parse(bad) is None, bad


def test_serialize_round_trips():
    for grid in every_grid():
        assert PracticeGrid.parse(grid.serialize()) == grid


def test_production_only_when_a_production_exercise_can_come_up():
    def production(value):
        return PracticeGrid.parse(value).practices_production()

    assert production("sentences,produce,type")  # cloze
    assert production("words,produce,tap")  # "How do you say ...?" card
    assert production("words,produce,type")  # recall the word
    assert not production("sentences,produce,tap")  # only tap exercises in sentences
    assert not production("sentences,words,understand,tap,type")


def test_older_builds_get_the_closest_families():
    def families(value):
        return PracticeGrid.parse(value).to_families()

    assert families(",".join(CHOICES)) == ("multiple_choice,typing,flashcards_meaning,flashcards_word", False)
    assert families("words,understand,produce,tap") == ("flashcards_meaning,flashcards_word", True)
    assert families("sentences,understand,tap") == ("multiple_choice", True)
    assert families("sentences,words,produce,type") == ("typing,flashcards_word", False)


def test_older_builds_show_at_least_what_the_learner_chose():
    # Never an empty family list, and nothing the learner chose goes missing
    # on the way to the old app and back -- except tapping, with words alone
    # and typing on too: its flashcards are either flipped or typed.
    for grid in every_grid():
        families, self_grade = grid.to_families()
        assert families
        back = PracticeGrid.from_families(families, self_grade)
        flip_or_type = not grid.sentences and grid.tap and grid.type
        for choice in CHOICES:
            if getattr(grid, choice) and not (flip_or_type and choice == "tap"):
                assert getattr(back, choice), (grid, choice)


def test_from_families_reads_the_older_choices():
    assert PracticeGrid.from_families(None, False) == PracticeGrid()
    assert PracticeGrid.from_families("flashcards_meaning,flashcards_word", True) == PracticeGrid(
        sentences=False, words=True, understand=True, produce=True, tap=True, type=False
    )
    assert PracticeGrid.from_families("multiple_choice", False) == PracticeGrid(
        sentences=True, words=False, understand=True, produce=True, tap=True, type=False
    )
