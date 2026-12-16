import {describe, expect, it} from 'vitest';
import {
  endsWithNegation,
  paginateCaptions,
  paginateShortsCaptions,
  splitsVietnameseCompound,
  type CaptionPage,
} from './captionPaging';

const lineText = (line: {text: string}[]) => line.map((w) => w.text).join(' ');
const pageText = (page: CaptionPage) => page.lines.flat().map((w) => w.text).join(' ');
const pageEndIndex = (page: CaptionPage) => {
  const flat = page.lines.flat();
  return flat[flat.length - 1].index + 1;
};

const assertNoNegationPageEnd = (words: readonly string[], pages: readonly CaptionPage[]) => {
  expect(pages.flatMap((p) => p.lines.flat().map((w) => w.text))).toEqual(words);
  for (let i = 0; i < pages.length - 1; i++) {
    const end = pageEndIndex(pages[i]);
    expect(endsWithNegation(words, end), `Page ${i} ended on negation: "${pageText(pages[i])}"`).toBe(false);
  }
};

describe('caption negation paging safety (3D.17)', () => {
  const n13Full = 'Công bằng mà nói, không phải ai cố nuốt cơm cũng bị thủng thực quản. Nhưng nguy cơ tổn thương vẫn rất cao.';
  const n13Single = 'Công bằng mà nói, không phải ai cố nuốt cơm cũng bị thủng thực quản.';

  for (const maxChars of [22, 18]) {
    it(`keeps "không phải" together with "ai" on N13 at maxChars=${maxChars}, maxLines=2`, () => {
      for (const sample of [n13Single, n13Full]) {
        const words = sample.split(' ');
        const pages = paginateCaptions(words, maxChars, 2);
        assertNoNegationPageEnd(words, pages);
        pages.forEach((p) => {
          expect(p.lines.length).toBeLessThanOrEqual(2);
          p.lines.forEach((l) => expect(lineText(l).length).toBeLessThanOrEqual(maxChars));
        });
        const negPage = pages.find((p) => pageText(p).toLowerCase().includes('không phải'));
        expect(negPage).toBeDefined();
        expect(pageText(negPage!)).toContain('không phải ai');
        // Breaks at the comma before "không phải" so the negation opens its own clause page.
        expect(pageText(pages[0])).toBe('Công bằng mà nói,');
      }
    });
  }

  it('never ends a page on "chưa", "đừng", "không nên", "đừng có", "chẳng", "chớ", "chả", or "không"', () => {
    const samples = [
      {
        text: 'Nhiều người thấy đỡ đau, chưa đi khám ngay dù xương vẫn còn kẹt trong họng.',
        phrase: 'chưa',
        follower: 'đi',
      },
      {
        text: 'Khi bị hóc xương cá, đừng cố nuốt thêm cơm nắm hay uống nước giấm.',
        phrase: 'đừng',
        follower: 'cố',
      },
      {
        text: 'Trong mọi tình huống khẩn cấp, không nên tự móc họng bằng tay tại nhà.',
        phrase: 'không nên',
        follower: 'tự',
      },
      {
        text: 'Nghe theo mẹo truyền miệng, đừng có chủ quan bỏ qua cơn đau kéo dài.',
        phrase: 'đừng có',
        follower: 'chủ',
      },
      {
        text: 'Thực tế trên lâm sàng, chẳng có mẹo dân gian nào đẩy xương an toàn.',
        phrase: 'chẳng',
        follower: 'có',
      },
      {
        text: 'Nếu thấy nuốt vướng tăng dần, chớ chờ qua đêm mới đến cơ sở y tế.',
        phrase: 'chớ',
        follower: 'chờ',
      },
      {
        text: 'Cách nuốt cơm nắm đó, chả giúp xương trôi xuống mà còn đẩy sâu hơn.',
        phrase: 'chả',
        follower: 'giúp',
      },
      {
        text: 'Theo khuyến cáo bác sĩ, KHÔNG tự dùng thuốc giảm đau trước khi nội soi.',
        phrase: 'không',
        follower: 'tự',
      },
    ];

    for (const {text, phrase, follower} of samples) {
      const words = text.split(' ');
      for (const maxChars of [22, 18]) {
        const pages = paginateCaptions(words, maxChars, 2);
        assertNoNegationPageEnd(words, pages);
        pages.forEach((p) => {
          expect(p.lines.length).toBeLessThanOrEqual(2);
          p.lines.forEach((l) => expect(lineText(l).length).toBeLessThanOrEqual(maxChars));
        });
        const negPage = pages.find((p) => pageText(p).toLowerCase().includes(phrase));
        expect(negPage).toBeDefined();
        expect(pageText(negPage!).toLowerCase()).toContain(`${phrase} ${follower}`);
      }
    }
  });

  it('shifts a negation phrase to the next page when tight budgets cannot fit >=4 words before it', () => {
    const words = ['Thực_quản', 'của_người', 'bệnh', 'không', 'phải', 'lúc_nào', 'cũng', 'bị', 'thủng.'];
    const pages = paginateCaptions(words, 18, 2);
    assertNoNegationPageEnd(words, pages);
    expect(pageText(pages[0])).toBe('Thực_quản của_người bệnh');
    expect(pageText(pages[1])).toContain('không phải lúc_nào');
  });

  it('matches negation words case-insensitively and ignores attached punctuation, but allows sentence-final question particles', () => {
    expect(endsWithNegation(['Không,', 'ăn', 'được'], 1)).toBe(true);
    expect(endsWithNegation(['Nói', 'KHÔNG', 'PHẢI,', 'ai', 'cũng'], 3)).toBe(true);
    expect(endsWithNegation(['Có', 'đúng', 'không?', 'Đừng', 'lo'], 3)).toBe(false);
    expect(endsWithNegation(['Có', 'đúng', 'không?', 'Đừng', 'lo'], 4)).toBe(true);
  });

  it('shifts a negation phrase to the next page in shorts fallback when DP budget is impossible', () => {
    const words = ['Siêu_dài_một_hai_ba_bốn', 'b', 'c', 'd', 'không', 'phải', 'ai', 'cũng', 'bị'];
    const pages = paginateShortsCaptions(words, 10, 2);
    assertNoNegationPageEnd(words, pages);
    expect(pageText(pages[0])).toBe('Siêu_dài_một_hai_ba_bốn b c d');
    expect(pageText(pages[1])).toBe('không phải ai cũng bị');
  });

  it('preserves existing paging behavior for sentences without negation and existing regression cases', () => {
    const existing = 'Men gan tăng chưa chắc gan bạn đang hỏng. Đây là điều xảy ra bên trong tế bào gan.'.split(' ');
    expect(paginateCaptions(existing, 42, 2).map((p) => p.lines.map(lineText))).toEqual([
      ['Men gan tăng chưa chắc gan bạn đang hỏng.'],
      ['Đây là điều xảy ra bên trong tế bào gan.'],
    ]);
    expect(paginateCaptions(existing, 24, 2)[0].lines.map(lineText)).toEqual([
      'Men gan tăng chưa chắc',
      'gan bạn đang hỏng.',
    ]);

    const noNeg = 'Máu từ tĩnh mạch cửa và động mạch gan hòa vào nhau, chảy qua xoang gan về tĩnh mạch trung tâm.'.split(' ');
    const pages = paginateCaptions(noNeg, 42, 2);
    expect(pages.flatMap((p) => p.lines.flat().map((w) => w.text))).toEqual(noNeg);
    pages.forEach((p) => {
      expect(p.lines.flat().length).toBeGreaterThanOrEqual(4);
      expect(p.lines.length).toBeLessThanOrEqual(2);
      p.lines.forEach((l) => expect(lineText(l).length).toBeLessThanOrEqual(42));
    });

    expect(paginateCaptions([], 42)).toEqual([]);
    expect(() => paginateCaptions(['gan'], 42)).toThrow(/four words/);
    expect(() => paginateCaptions(['a'.repeat(42), 'b'.repeat(42), 'c'.repeat(42), 'd'.repeat(42)], 42)).toThrow(/line budget/);
  });
});

describe('9:16 Vietnamese compound protection (FX.20)', () => {
  const assertNoSplitCompounds = (words: readonly string[], pages: readonly CaptionPage[]) => {
    expect(pages.flatMap((p) => p.lines.flat().map((w) => w.text))).toEqual(words);
    for (let pi = 0; pi < pages.length; pi++) {
      const page = pages[pi];
      for (let li = 0; li < page.lines.length - 1; li++) {
        const lineEnd = page.lines[li][page.lines[li].length - 1].index + 1;
        expect(
          splitsVietnameseCompound(words, lineEnd),
          `Line break split compound "${words[lineEnd - 1]} ${words[lineEnd]}" in page "${pageText(page)}"`,
        ).toBe(false);
      }
      if (pi < pages.length - 1) {
        const pEnd = pageEndIndex(page);
        expect(
          splitsVietnameseCompound(words, pEnd),
          `Page break split compound "${words[pEnd - 1]} ${words[pEnd]}" after "${pageText(page)}"`,
        ).toBe(false);
      }
    }
  };

  it('never splits "âm đạo" or "hậu môn" across lines or pages on PYH-006 CL01 S81', () => {
    const s81 =
      'Nếu bao rách lúc quan hệ qua đường âm đạo hoặc hậu môn và có khả năng tiếp xúc dịch mang HIV, bạn cũng cần sớm gặp bác sĩ.';
    const words = s81.split(' ');
    for (const maxChars of [22, 18, 24]) {
      const pages = paginateShortsCaptions(words, maxChars, 2);
      assertNoNegationPageEnd(words, pages);
      assertNoSplitCompounds(words, pages);
      pages.forEach((p) => {
        expect(p.lines.length).toBeLessThanOrEqual(2);
        p.lines.forEach((l) => expect(lineText(l).length).toBeLessThanOrEqual(maxChars));
      });
      const amDaoLine = pages.flatMap((p) => p.lines).find((l) => lineText(l).includes('âm đạo'));
      const hauMonLine = pages.flatMap((p) => p.lines).find((l) => lineText(l).includes('hậu môn'));
      expect(amDaoLine).toBeDefined();
      expect(hauMonLine).toBeDefined();
    }
  });

  it('protects common medical/clinical compounds and spoken numbers across CL01 narrations in 9:16', () => {
    const samples = [
      'Tìm bệnh viện chuyên khoa truyền nhiễm hoặc phòng khám ngoại trú HIV có thuốc dự phòng. Hỏi hướng chuyển nếu nơi đó chưa cấp được.',
      'Ghi lại giờ xảy ra sự cố. Khi gặp bác sĩ, hãy kể rõ dịch có thể đã chạm vào đâu.',
      'Hỏi xem bạn có cần bắt đầu thuốc dự phòng ngay không. Nếu được chỉ định, bắt đầu càng sớm càng tốt, lý tưởng trong hai mươi bốn giờ đầu. Mốc muộn nhất là bảy mươi hai giờ từ sự cố.',
      'Nếu được kê thuốc, hãy uống theo đơn mỗi ngày, đủ hai mươi tám ngày liên tục.',
      'Nếu bị kim đâm xuyên da, rửa ngay dưới vòi nước sạch bằng xà phòng, tránh nặn bóp rồi đến cơ sở y tế.',
    ];
    for (const sample of samples) {
      const words = sample.split(' ');
      const pages = paginateShortsCaptions(words, 22, 2);
      assertNoNegationPageEnd(words, pages);
      assertNoSplitCompounds(words, pages);
      pages.forEach((p) => {
        expect(p.lines.length).toBeLessThanOrEqual(2);
        p.lines.forEach((l) => expect(lineText(l).length).toBeLessThanOrEqual(22));
      });
    }
  });

  it('does not split compounds in the shorts fallback chunker', () => {
    const words = ['Siêu_dài_một_hai_ba_bốn', 'b', 'c', 'd', 'e', 'âm', 'đạo', 'hậu', 'môn'];
    const pages = paginateShortsCaptions(words, 10, 2);
    assertNoSplitCompounds(words, pages);
  });

  it('keeps 16:9 landscape paging behavior unchanged (compound rule only applies to 9:16)', () => {
    const line = 'Nếu bao rách lúc quan hệ qua đường âm đạo hoặc hậu môn và có khả năng tiếp xúc dịch mang HIV.';
    const words = line.split(' ');
    const landscapeDefault = paginateCaptions(words, 42, 2);
    const landscapeExplicitOff = paginateCaptions(words, 42, 2, {protectVietnameseCompounds: false});
    expect(landscapeDefault).toEqual(landscapeExplicitOff);
  });
});
