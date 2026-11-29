"""Unit and workflow integration tests for Vietnamese script style linting."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from healthvideo.cli import app
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.script import Script, ScriptLine
from healthvideo.domain.script_style import StyleIssue, lint_script_style
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows.draft import submit_draft
from healthvideo.workflows.review_html import render_medical_packet
from tests.workflows.test_draft import SOURCE, _evidence_ready

RUNNER = CliRunner()


def _draft_ready_inputs(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    project = _evidence_ready(tmp_path)
    script = tmp_path / "script.yaml"
    shutil.copy2(SOURCE / "script/script.yaml", script)
    return (project, script, SOURCE / "storyboard/storyboard.yaml",
            SOURCE / "assets/asset-manifest.yaml")


def test_meta_visual_blocked() -> None:
    script = Script(
        title="Test meta visual",
        lines=[
            ScriptLine(
                id="L01",
                text="Ô vuông trên màn hình là một phần dịch",
                claim_id="C01",
            ),
        ],
    )
    issues = lint_script_style(script)
    assert any(
        issue.line_id == "L01"
        and issue.rule == "meta_visual"
        and issue.severity == "block"
        for issue in issues
    )
    assert StyleIssue(
        line_id="L01",
        rule="meta_visual",
        excerpt="trên màn hình",
        severity="block",
    ) in issues


def test_presenter_cliche_blocked() -> None:
    script = Script(
        title="Test presenter cliche",
        lines=[
            ScriptLine(
                id="L01",
                text="Video này bắt đầu từ khoảnh khắc dịch trong khớp bão hòa.",
                claim_id="C01",
            ),
            ScriptLine(
                id="L02",
                text="Điều cần giữ lại từ các nguồn là ba chuyện khác nhau.",
                claim_id="C01",
            ),
        ],
    )
    issues = lint_script_style(script)
    blocked_lines = {
        issue.line_id
        for issue in issues
        if issue.rule == "presenter_cliche" and issue.severity == "block"
    }
    assert blocked_lines == {"L01", "L02"}


def test_repeated_caveat_blocked() -> None:
    repeated_sentence_script = Script(
        title="Test repeated caveat sentence",
        lines=[
            ScriptLine(
                id="L01",
                text=(
                    "Urat vượt ngưỡng bão hòa sẽ kết tủa. "
                    "Mô hình này chưa cho biết nguy cơ của từng cá nhân."
                ),
                claim_id="C01",
            ),
            ScriptLine(
                id="L02",
                text=(
                    "Tinh thể có thể nằm yên trong khớp. "
                    "Mô hình này chưa cho biết nguy cơ của từng cá nhân."
                ),
                claim_id="C01",
            ),
        ],
    )
    issues_sentence = lint_script_style(repeated_sentence_script)
    assert any(
        issue.rule == "repeated_caveat" and issue.severity == "block"
        for issue in issues_sentence
    )

    repeated_phrase_script = Script(
        title="Test repeated caveat phrase across 3 lines",
        lines=[
            ScriptLine(
                id="L01",
                text="Kết quả đầu tiên quan sát từ thí nghiệm ngoài cơ thể.",
                claim_id="C01",
            ),
            ScriptLine(
                id="L02",
                text="Bước tạo mầm này cũng dựa vào thí nghiệm ngoài cơ thể.",
                claim_id="C01",
            ),
            ScriptLine(
                id="L03",
                text="Tốc độ lớn của kim được đo trong thí nghiệm ngoài cơ thể.",
                claim_id="C01",
            ),
        ],
    )
    issues_phrase = lint_script_style(repeated_phrase_script)
    assert any(
        issue.line_id == "L03"
        and issue.rule == "repeated_caveat"
        and issue.severity == "block"
        for issue in issues_phrase
    )


def test_new_style_sample_passes() -> None:
    script = Script(
        title="Gút cấp — vì sao dịch khớp kết tinh rồi bùng viêm?",
        format_profile="explain_first_v1",
        lines=[
            ScriptLine(
                id="L01",
                purpose="content",
                arc_beat=1,
                claim_id="M08",
                text=(
                    "Ai từng lên cơn gút thì sẽ nhớ mãi cái đau đó. Khớp sưng lên, "
                    "đau tới mức chạm nhẹ cũng thấy buốt. Còn người xung quanh thì "
                    "kiểu gì cũng hỏi đúng một câu: hôm qua ăn gì đấy?"
                ),
            ),
            ScriptLine(
                id="L03",
                purpose="content",
                arc_beat=2,
                claim_id="M01",
                text=(
                    "Nhân vật chính hôm nay tên là urat. Nhiều người quen gọi nó là "
                    "axit uric. Bình thường, urat nằm hòa tan trong dịch, giống đường "
                    "tan trong cốc nước, nhìn vào chẳng thấy gì."
                ),
            ),
            ScriptLine(
                id="L04",
                purpose="content",
                arc_beat=3,
                claim_id="M01",
                text=(
                    "Có điều cốc nước chỉ hòa được chừng ấy đường thôi. Bỏ thêm nữa "
                    "là đường không tan hết, lắng xuống đáy. Urat cũng vậy: dịch chỉ "
                    "giữ được một lượng urat nhất định ở dạng hòa tan."
                ),
            ),
            ScriptLine(
                id="L06",
                purpose="content",
                arc_beat=4,
                claim_id="M02",
                text=(
                    "Khi lượng urat vượt quá mức dịch giữ được, người ta gọi là quá "
                    "bão hòa. Lúc này urat bắt đầu túm lại thành những hạt rất nhỏ, "
                    "gọi là mầm tinh thể. Rồi mầm cứ thế lớn dần lên."
                ),
            ),
            ScriptLine(
                id="L08",
                purpose="content",
                arc_beat=4,
                claim_id="M04",
                text=(
                    "Nghe tới kim là nhiều người gật gù ngay: à, thì ra kim đâm vào "
                    "nên đau. Nghe rất hợp lý. Có điều nếu đúng như vậy thì có một "
                    "chuyện rất khó giải thích."
                ),
            ),
            ScriptLine(
                id="L09",
                purpose="content",
                arc_beat=5,
                claim_id="M05",
                text=(
                    "Tinh thể có thể nằm sẵn trong khớp mà người ta chẳng thấy gì cả. "
                    "Không sưng, không đau. Tinh thể vẫn ở đó, nhưng cơn gút chưa nổ ra."
                ),
            ),
            ScriptLine(
                id="L20",
                purpose="content",
                arc_beat=7,
                claim_id=None,
                text=(
                    "Video này chỉ để hiểu cơ chế thôi. Nó không thay được buổi khám, "
                    "và cũng đừng dựa vào nó để tự chọn hay đổi thuốc nhé."
                ),
            ),
            ScriptLine(
                id="L21",
                purpose="outro",
                arc_beat=7,
                claim_id=None,
                text=(
                    "Nếu mình có chỗ nào chưa đúng, hoặc bạn có câu hỏi, cứ để lại "
                    "bình luận. Cảm ơn bạn đã xem."
                ),
            ),
        ],
    )
    issues = lint_script_style(script)
    blocks = [issue for issue in issues if issue.severity == "block"]
    assert blocks == []


def test_old_gout_script_flags() -> None:
    script = Script(
        title="Old gout script sample",
        format_profile="explain_first_v1",
        lines=[
            ScriptLine(
                id="N03",
                claim_id="M01",
                text=(
                    "Ô vuông trên màn hình là một phần dịch được phóng đại để dễ nhìn. "
                    "Nó không phải hình cắt giải phẫu đầy đủ của khớp. Các chấm nhỏ "
                    "tượng trưng cho một chất đang hòa tan. Hãy nhìn cách chúng nằm "
                    "rải ra trong ô dịch. Chúng ta dùng cùng ô này suốt phần sau, để "
                    "thấy lúc nào chất còn hòa tan và lúc nào xuất hiện hạt rắn."
                ),
            ),
            ScriptLine(
                id="N04",
                claim_id="M01",
                text=(
                    "Chất đang nói tới là urat, tên sẽ được dùng từ đây. Câu hỏi "
                    "thường gọi là axit uric kết tinh; hình mô phỏng đang theo dõi "
                    "urat trong dịch. Mỗi chấm chỉ là ký hiệu để theo dõi câu chuyện. "
                    "Đừng đếm chấm để suy ra kết quả xét nghiệm. Hình này không mô tả "
                    "nguyên tử, không có thước đo và không cho biết nồng độ của một "
                    "người cụ thể."
                ),
            ),
            ScriptLine(
                id="N05",
                claim_id="M05",
                text=(
                    "Bây giờ đổi sang ô phóng đại tế bào. Màu xanh là ký hiệu cho "
                    "tế bào miễn dịch; vệt sáng nhỏ gợi một mảnh chất rắn ở gần nó. "
                    "Cảnh đang yên để nhắc một điều: lắng đọng có thể tồn tại mà chưa "
                    "có triệu chứng. Đây là sơ đồ quan hệ giữa các thành phần. Đường "
                    "viền và màu sắc không phải ảnh quan sát trực tiếp dưới kính hiển vi."
                ),
            ),
            ScriptLine(
                id="N09",
                claim_id="M05",
                text=(
                    "Có chuông chưa có nghĩa cả khu phố phải nghe báo động. Ở ô tế "
                    "bào, một mảnh lắng đọng không đủ để kết luận cơn viêm đang diễn "
                    "ra. Nhìn thấy nguyên liệu của câu chuyện khác với nhìn thấy cả "
                    "câu chuyện đã xảy ra. Ẩn dụ chuông nằm im có giới hạn: phản ứng "
                    "viêm cần những điều kiện sinh học cụ thể để khởi động. Tăng urat, "
                    "có lắng đọng và có cơn viêm đau cần được phân biệt."
                ),
            ),
        ],
    )
    issues = lint_script_style(script)
    for expected_line in ("N03", "N04", "N05", "N09"):
        line_blocks = [
            issue
            for issue in issues
            if issue.line_id == expected_line and issue.severity == "block"
        ]
        assert line_blocks, f"Expected at least one block on {expected_line}"


def test_warn_rules_detected() -> None:
    long_30_words = " ".join(["cơ chế sinh học diễn ra âm thầm"] * 7) + "."
    script = Script(
        title="Test warn rules",
        lines=[
            ScriptLine(
                id="L01",
                claim_id="C01",
                text=(
                    "Đó không phải là gai nhọn mà là tín hiệu. "
                    "Cũng không phải là va chạm mà là phản ứng. "
                    "Và không phải là trầy xước mà là báo động."
                ),
            ),
            ScriptLine(
                id="L02",
                claim_id="C01",
                text=(
                    "Nó gồm đại thực bào, bạch cầu và mô khớp. "
                    "Cần chú ý nhiệt độ, độ toan và nồng độ. "
                    "Ta phân biệt tăng urat, lắng đọng và cơn đau. "
                    "Hãy nhớ giải phẫu, sinh lý và bệnh học."
                ),
            ),
            ScriptLine(
                id="L03",
                claim_id="C01",
                text=(
                    f"{long_30_words} "
                    "Ẩn dụ cốc nước chỉ mở đầu. Ví dụ quả chuông giúp hình dung phần sau."
                ),
            ),
        ],
    )
    issues = lint_script_style(script)
    warn_rules = {issue.rule for issue in issues if issue.severity == "warn"}
    assert {"not_x_but_y", "triad", "long_sentence", "metaphor_disclaimer"} <= warn_rules


def test_draft_step_rejects_style_block(tmp_path: Path) -> None:
    project, script_path, storyboard_path, assets_path = _draft_ready_inputs(tmp_path)
    data = read_yaml(script_path)
    data["lines"][0]["text"] = (
        "Ô vuông trên màn hình là một phần dịch. " + data["lines"][0]["text"]
    )
    write_yaml_atomic(script_path, data)

    with pytest.raises(ValueError, match=r"script style block.*L01.*meta_visual"):
        submit_draft(project, script_path, storyboard_path, assets_path)

    cli_res = RUNNER.invoke(
        app,
        [
            "step",
            "draft",
            str(project),
            "--script",
            str(script_path),
            "--storyboard",
            str(storyboard_path),
            "--assets",
            str(assets_path),
        ],
    )
    assert cli_res.exit_code == 1
    assert "meta_visual" in cli_res.stdout
    assert "L01" in cli_res.stdout
    assert (
        ProjectManifestV2.model_validate(read_yaml(project / "project.yaml")).state
        is WorkflowState.EVIDENCE_READY
    )


def test_draft_step_records_style_warnings_in_packet(tmp_path: Path) -> None:
    project, script_path, storyboard_path, assets_path = _draft_ready_inputs(tmp_path)
    data = read_yaml(script_path)
    data["lines"][0]["text"] = (
        "Ẩn dụ cốc nước rất quen thuộc. Ví dụ chiếc chuông giúp hình dung dễ hơn. "
        + data["lines"][0]["text"]
    )
    write_yaml_atomic(script_path, data)
    board = read_yaml(storyboard_path)
    for scene in board["scenes"]:
        if scene.get("script_line_id") == data["lines"][0]["id"]:
            scene["narration"] = data["lines"][0]["text"]
    storyboard_path = tmp_path / "storyboard.yaml"
    write_yaml_atomic(storyboard_path, board)

    cli_res = RUNNER.invoke(
        app,
        [
            "step",
            "draft",
            str(project),
            "--script",
            str(script_path),
            "--storyboard",
            str(storyboard_path),
            "--assets",
            str(assets_path),
        ],
    )
    assert cli_res.exit_code == 0, cli_res.stdout
    assert "warn [L01] (metaphor_disclaimer)" in cli_res.stdout
    style_lint = project / "revisions/001/reviews/style-lint.json"
    assert style_lint.is_file()
    html = render_medical_packet(project / "revisions/001")
    assert "<h2>Văn phong</h2>" in html
    assert "metaphor_disclaimer" in html


def _rules(*texts: str) -> set[tuple[str, str]]:
    script = Script(title="AI signs", lines=[
        ScriptLine(id=f"L{index:02}", text=text, claim_id="C01")
        for index, text in enumerate(texts, start=1)
    ])
    return {(issue.rule, issue.severity) for issue in lint_script_style(script)}


def test_ai_writing_signs_block_chatbot_summaries_and_markup() -> None:
    assert ("ai_chatbot", "block") in _rules("Tóm lại, urat lắng trong khớp.")
    assert ("ai_chatbot", "block") in _rules("Câu hỏi hay đấy, vì sao lại đau?")
    assert ("ai_markup", "block") in _rules("Urat **kết tinh** ở khớp lạnh.")
    assert ("ai_markup", "block") in _rules("Urat kết tinh [chèn số liệu].")


def test_ai_writing_signs_warn_puffery_vocab_dash_and_parallelism() -> None:
    assert ("ai_puffery", "warn") in _rules("Urat đóng vai trò then chốt trong cơn đau.")
    assert ("ai_puffery", "warn") in _rules("Nhiều nghiên cứu cho thấy khớp lạnh dễ kết tinh.")
    assert ("ai_em_dash", "warn") in _rules("Urat — chất thải của purin — lắng xuống.")
    vocab = ["Một hành trình thực sự sâu sắc.", "Chìa khóa vô cùng toàn diện."]
    assert ("ai_vocab", "warn") in _rules(*vocab)
    assert ("ai_vocab", "warn") not in _rules("Chuyện này thực sự lạ.")
    assert ("not_x_but_y", "warn") in _rules(
        "Không chỉ đau mà còn sưng.", "Do viêm chứ không phải kim đâm.",
        "Không phải kim mà là viêm.")


def test_plain_human_sentence_passes_ai_rules() -> None:
    rules = _rules("Urat là chất thải khi cơ thể phân giải purin. Máu có quá nhiều thì nó kết tinh.")
    assert not {rule for rule, _ in rules if rule.startswith("ai_")}


def test_ai_outline_numbering_warns_from_second_line() -> None:
    single = Script(
        title="Single outline marker",
        lines=[
            ScriptLine(
                id="L01",
                claim_id="C01",
                text="Câu hỏi thứ nhất là vì sao đường huyết tăng sau bữa ăn.",
            ),
            ScriptLine(
                id="L02",
                claim_id="C01",
                text="Tuyến tụy tiết insulin để đưa đường vào tế bào.",
            ),
        ],
    )
    assert not any(i.rule == "ai_outline_numbering" for i in lint_script_style(single))

    repeated = Script(
        title="Spoken outline numbering",
        lines=[
            ScriptLine(
                id="L01",
                claim_id="C01",
                text="Câu hỏi thứ nhất: vì sao tinh thể urat lại lắng ở ngón chân cái.",
            ),
            ScriptLine(
                id="L02",
                claim_id="C01",
                text="Câu hỏi thứ hai: vì sao uống rượu bia tối nay thì sáng mai đau khớp.",
            ),
            ScriptLine(
                id="L03",
                claim_id="C01",
                text="Điều thứ ba cần nhìn kỹ là thận thải urat chậm lại khi thiếu nước.",
            ),
            ScriptLine(
                id="L04",
                claim_id="C01",
                text="Phần thứ nhất nói về ăn uống, còn ý thứ hai nằm ở giấc ngủ.",
            ),
        ],
    )
    outline_issues = [
        i for i in lint_script_style(repeated) if i.rule == "ai_outline_numbering"
    ]
    assert [(i.line_id, i.severity) for i in outline_issues] == [
        ("L02", "warn"),
        ("L03", "warn"),
        ("L04", "warn"),
    ]


def test_ai_rhetorical_question_spam_warns_above_allowance() -> None:
    within_allowance = Script(
        title="Within rhetorical allowance",
        lines=[
            ScriptLine(
                id="L01",
                claim_id="C01",
                text="Vì sao khớp sưng về đêm? Nhiệt độ ở bàn chân hạ xuống khi ngủ.",
            ),
            ScriptLine(
                id="L02",
                claim_id="C01",
                text="Còn chuyện ăn hải sản thì sao? Nó làm tăng nguồn purin trong ngày.",
            ),
            ScriptLine(
                id="L03",
                claim_id="C01",
                text="Hôm qua bạn ăn gì đấy?",
            ),
            ScriptLine(
                id="L04",
                claim_id="C01",
                text="Khớp đau nhói vào rạng sáng. Chuyện gì đang xảy ra trong dịch khớp?",
            ),
        ],
    )
    assert not any(
        i.rule == "ai_rhetorical_question_spam"
        for i in lint_script_style(within_allowance)
    )

    spam = Script(
        title="Rhetorical Q&A spam",
        lines=[
            ScriptLine(
                id="L01",
                claim_id="C01",
                text="Vì sao mạch máu cứng dần theo tuổi? Lớp nội mạc bị viêm âm ỉ kéo dài.",
            ),
            ScriptLine(
                id="L02",
                claim_id="C01",
                text="Huyết áp tăng thì tim chịu gì? Cơ tim phải bóp mạnh hơn qua từng nhịp.",
            ),
            ScriptLine(
                id="L03",
                claim_id="C01",
                text="Ăn mặn liên quan thế nào? Muối kéo nước vào lòng mạch làm tăng áp lực.",
            ),
            ScriptLine(
                id="L04",
                claim_id="C01",
                text="Vậy đo ở nhà có ích không? Nó cho thấy con số thật ngoài phòng khám.",
            ),
        ],
    )
    qa_issues = [
        i for i in lint_script_style(spam) if i.rule == "ai_rhetorical_question_spam"
    ]
    assert [(i.line_id, i.severity) for i in qa_issues] == [
        ("L03", "warn"),
        ("L04", "warn"),
    ]

    # 30 non-exempt lines => allowance is max(2, int(30 * 0.10)) == 3; 4th warns.
    thirty_lines = [
        ScriptLine(
            id=f"L{idx:02}",
            claim_id="C01",
            text=(
                f"Câu hỏi số {idx} là gì? Đây là câu trả lời ngắn gọn cho ý {idx}."
                if idx <= 4
                else f"Ý giải thích bình thường số {idx} về cơ chế mạch máu."
            ),
        )
        for idx in range(1, 31)
    ]
    qa_30 = [
        i
        for i in lint_script_style(Script(title="30 lines", lines=thirty_lines))
        if i.rule == "ai_rhetorical_question_spam"
    ]
    assert [(i.line_id, i.severity) for i in qa_30] == [("L04", "warn")]


def test_ai_simile_crutch_warns_from_third_match() -> None:
    two_matches = Script(
        title="Two similes ok",
        lines=[
            ScriptLine(
                id="L01",
                claim_id="C01",
                text="Áp lực trong lòng mạch cứ như ống nước bị bóp đầu vòi.",
            ),
            ScriptLine(
                id="L02",
                claim_id="C01",
                text="Nghe hợp lý lắm, nhưng cơ thể phản ứng phức tạp hơn thế.",
            ),
        ],
    )
    assert not any(
        i.rule == "ai_simile_crutch" for i in lint_script_style(two_matches)
    )

    four_matches = Script(
        title="Simile crutch overuse",
        lines=[
            ScriptLine(
                id="L01",
                claim_id="C01",
                text="Tinh thể cứ như mảnh kính nằm yên trong bao khớp.",
            ),
            ScriptLine(
                id="L02",
                claim_id="C01",
                text="Nghe hợp lý lắm khi nghĩ rằng ăn đạm là lên cơn ngay.",
            ),
            ScriptLine(
                id="L03",
                claim_id="C01",
                text="Chẳng khác nào đổ thêm dầu vào đốm lửa còn âm ỉ.",
            ),
            ScriptLine(
                id="L04",
                claim_id="C01",
                text="Cơ thể không phải phòng thử nghiệm mà phản ứng giống hệt nhau.",
            ),
        ],
    )
    simile_issues = [
        i for i in lint_script_style(four_matches) if i.rule == "ai_simile_crutch"
    ]
    assert [(i.line_id, i.severity) for i in simile_issues] == [
        ("L03", "warn"),
        ("L04", "warn"),
    ]


def test_ai_flat_cadence_ignores_short_scripts() -> None:
    # 9 lines (< 10) with flat 16-word sentences and 3 sentences per line: must NOT warn.
    flat_line = (
        "Mỗi khi nồng độ đường trong máu tăng cao sau bữa ăn nhiều tinh bột trắng. "
        "Tuyến tụy lập tức tiết thêm nội tiết tố để đưa đường vào bên trong tế bào. "
        "Nhưng nếu tình trạng này lặp đi lặp lại mỗi ngày thì tế bào dần bớt nhạy."
    )
    short_script = Script(
        title="Short flat fixture",
        lines=[
            ScriptLine(id=f"L{idx:02}", claim_id="C01", text=flat_line)
            for idx in range(1, 10)
        ],
    )
    assert not any(
        i.rule == "ai_flat_cadence" for i in lint_script_style(short_script)
    )


def test_ai_flat_cadence_warns_on_low_burstiness() -> None:
    # 10 lines x 3 sentences = 30 sentences, all 14-18 words, 0 short sentences (<= 8 words),
    # and NO contrast pivots so only low_burstiness triggers.
    lines = [
        ScriptLine(
            id=f"L{idx:02}",
            claim_id="C01",
            text=(
                f"Mạch máu nhỏ ở đáy mắt và thận chịu áp lực cao trong giai đoạn {idx} kéo dài. "
                f"Thành mạch phải dày lên từng chút một để chống lại dòng máu chảy xiết mỗi ngày. "
                f"Người bệnh thường chưa thấy triệu chứng rõ rệt trong suốt nhiều năm đầu tiên của bệnh."
            ),
        )
        for idx in range(1, 11)
    ]
    cadence_issues = [
        i
        for i in lint_script_style(Script(title="Low burstiness", lines=lines))
        if i.rule == "ai_flat_cadence"
    ]
    assert len(cadence_issues) == 1
    assert cadence_issues[0].severity == "warn"
    assert cadence_issues[0].line_id == "L01"


def test_ai_flat_cadence_warns_on_uniform_mini_essay_blocks() -> None:
    # 10 lines: L01 is 2 sentences, L02-L09 are 3 sentences (80% >= 65%), L10 is 2 sentences.
    # Many short sentences (<= 8 words) so low_burstiness is FALSE; uniform_blocks triggers
    # and reports L02 as the start of the longest 3-4 sentence run.
    lines: list[ScriptLine] = [
        ScriptLine(
            id="L01",
            claim_id="C01",
            text="Khớp đau nhói lúc nửa đêm. Nhiều người tưởng do bong gân.",
        )
    ]
    pivots = ["Nhưng", "Tiếc là", "Thực ra", "Thực tế", "Có điều"]
    for idx in range(2, 10):
        pivot = pivots[(idx - 2) % len(pivots)]
        lines.append(
            ScriptLine(
                id=f"L{idx:02}",
                claim_id="C01",
                text=(
                    f"Ngón chân sưng đỏ ở bước {idx}. "
                    f"{pivot} cơn viêm đã âm ỉ từ trước. "
                    "Bạch cầu kéo đến làm khớp nóng rát."
                ),
            )
        )
    lines.append(
        ScriptLine(
            id="L10",
            claim_id="C01",
            text="Cơn đau rồi sẽ dịu xuống. Tinh thể vẫn nằm lại trong khớp.",
        )
    )
    cadence_issues = [
        i
        for i in lint_script_style(Script(title="Uniform blocks", lines=lines))
        if i.rule == "ai_flat_cadence"
    ]
    assert len(cadence_issues) == 1
    assert cadence_issues[0].severity == "warn"
    assert cadence_issues[0].line_id == "L02"


def test_natural_varied_human_script_produces_zero_new_ai_warnings() -> None:
    natural_lines = [
        ScriptLine(
            id="L01",
            claim_id="C01",
            text="Đau gút lúc ba giờ sáng là cảm giác khó quên.",
        ),
        ScriptLine(
            id="L02",
            claim_id="C01",
            text=(
                "Chạm nhẹ tấm chăn cũng buốt. "
                "Người nhà nhìn vào hay hỏi ngay tối qua lỡ ăn món gì nhiều đạm."
            ),
        ),
        ScriptLine(
            id="L03",
            claim_id="C01",
            text="Chuyện không đơn giản chỉ nằm ở một bữa tiệc.",
        ),
        ScriptLine(
            id="L04",
            claim_id="C01",
            text=(
                "Trong máu ai cũng có sẵn urat, sinh ra khi cơ thể xử lý purin từ thức ăn "
                "và từ chính các tế bào già bị phân hủy mỗi ngày. "
                "Thận lọc phần lớn lượng urat này ra ngoài qua nước tiểu."
            ),
        ),
        ScriptLine(
            id="L05",
            claim_id="C01",
            text="Mọi thứ vẫn êm khi thận lọc kịp.",
        ),
        ScriptLine(
            id="L06",
            claim_id="C01",
            text=(
                "Vì sao lại có lúc urat lắng xuống thành tinh thể? "
                "Khi nồng độ trong máu cao kéo dài, dịch khớp không còn giữ hết urat ở dạng hòa tan nữa."
            ),
        ),
        ScriptLine(
            id="L07",
            claim_id="C01",
            text=(
                "Nó giống như pha đường vào ly nước nguội: cho thêm nữa là đường lắng xuống đáy. "
                "Ở khớp ngón chân cái, nhiệt độ thường thấp hơn phần thân nên tinh thể dễ hình thành hơn."
            ),
        ),
        ScriptLine(
            id="L08",
            claim_id="C01",
            text=(
                "Tinh thể hình kim cứ như nằm phục sẵn ở đó suốt nhiều tháng trời. "
                "Không sưng. Không đỏ. Người mang tinh thể vẫn đi lại bình thường như chưa có chuyện gì."
            ),
        ),
        ScriptLine(
            id="L09",
            claim_id="C01",
            text=(
                "Rồi một đêm bạn uống ít nước, ăn mặn, hoặc cơ thể mệt sau chuyến đi dài. "
                "Nồng độ urat dao động mạnh khiến lớp tinh thể bong ra vào dịch khớp. "
                "Tế bào miễn dịch lập tức nhận diện chúng là vật lạ. "
                "Chúng nuốt tinh thể, vỡ ra, rồi gọi hàng loạt bạch cầu khác kéo tới. "
                "Cả vùng khớp bùng viêm dữ dội chỉ sau vài giờ."
            ),
        ),
        ScriptLine(
            id="L10",
            claim_id="C01",
            text="Đó là lý do cơn đau ập tới nhanh đến vậy.",
        ),
        ScriptLine(
            id="L11",
            claim_id="C01",
            text=(
                "Hết đau có nghĩa là hết tinh thể chưa? "
                "Chưa hẳn, vì cơn viêm tự lắng sau một hai tuần dù các tinh thể cũ vẫn còn nằm trong mô khớp."
            ),
        ),
        ScriptLine(
            id="L12",
            claim_id="C01",
            text=(
                "Muốn giảm các đợt bùng phát về sau, bác sĩ thường theo dõi chỉ số axit uric máu "
                "qua nhiều tháng để tinh thể tan dần thay vì chỉ dập đau từng cơn."
            ),
        ),
        ScriptLine(
            id="L13",
            arc_beat=7,
            claim_id=None,
            text=(
                "Video này chỉ giúp hiểu cơ chế bệnh. "
                "Nó không thay được buổi khám và cũng đừng tự chọn hay đổi thuốc tại nhà."
            ),
        ),
    ]
    issues = lint_script_style(Script(title="Natural human gout script", lines=natural_lines))
    new_ai_rules = {
        "ai_outline_numbering",
        "ai_rhetorical_question_spam",
        "ai_simile_crutch",
        "ai_flat_cadence",
    }
    assert not [i for i in issues if i.rule in new_ai_rules]
    assert not [i for i in issues if i.severity == "block"]
