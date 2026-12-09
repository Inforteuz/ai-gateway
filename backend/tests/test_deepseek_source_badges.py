"""DeepSeek source chips must not reach the answer (prod 2026-12-09, playground, Sable 3.5).

innerText turned each chip into a dash and a number on their own lines. A lone "-" line under
a sentence is a Markdown setext underline, so the site showed that sentence as a large heading.
"""
from cluster.adapters.deepseek_adapter import DeepSeekAdapter, strip_source_badges

PROD = ("Men Sable 3.5. Qidiruv natijalariga ko'ra, eng so'nggi qo'shiq 2026-yil 6-sentabr.-\n15\n\n"
        "Bundan oldin u 2026-yil 16-iyulda singl chiqargan va videoklipida ham ishtirok etgan.-\n4\n-\n5\n-")


def test_the_prod_answer_loses_its_badges():
    assert strip_source_badges(PROD) == (
        "Men Sable 3.5. Qidiruv natijalariga ko'ra, eng so'nggi qo'shiq 2026-yil 6-sentabr.\n\n"
        "Bundan oldin u 2026-yil 16-iyulda singl chiqargan va videoklipida ham ishtirok etgan.")


def test_no_line_is_left_that_markdown_reads_as_a_heading_underline():
    for line in strip_source_badges(PROD).split("\n"):
        assert line.strip() not in ("-", "–", "—", "−")


def test_a_badge_in_the_middle_of_a_paragraph_and_other_dashes():
    assert strip_source_badges("Birinchi gap.–\n3\nIkkinchi gap.") == "Birinchi gap.\nIkkinchi gap."
    assert strip_source_badges("Matn.\n-\n7\n\nKeyingi.") == "Matn.\n\nKeyingi."


def test_ordinary_text_is_untouched():
    for text in ("2026-yil 6-sentabr.", "Narxlar:\n- 15 ming\n- 20 ming", "Jami: 10-\n15 kun orasida",
                 "1\n2\n3", "Sarlavha\n\n- birinchi\n- ikkinchi", "a - b\n12", "Hisob: 15\n-\n"):
        assert strip_source_badges(text) == text


def test_code_fences_are_left_alone():
    code = "Mana kod:\n```\nx = 1.-\n15\n```\nTayyor.-\n2"
    assert strip_source_badges(code) == "Mana kod:\n```\nx = 1.-\n15\n```\nTayyor."
    unclosed = "Kod:\n```\nprint(1).-\n15"
    assert strip_source_badges(unclosed) == unclosed


def test_the_adapter_cleans_final_and_live_text():
    adapter = DeepSeekAdapter()
    assert adapter.clean_text("​OK.-\n1") == "OK."
    assert adapter.partial_text(PROD).endswith("ishtirok etgan.")
