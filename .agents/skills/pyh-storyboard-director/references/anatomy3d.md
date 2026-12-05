# Viết cảnh giải phẫu 3D

Mỗi cảnh chọn một `template`. Khai `organs` bằng các khóa tài sản cần cho cảnh. `vessel` cũng lấy khóa tài sản, còn `anchor` có thể là tài sản hoặc neo con đã đăng ký. Đưa cơ quan chính lên đầu `organs`. Với `organ_cutaway`, đặt cơ quan cần cắt ở đầu. Với `vessel_flow`, khai `flows` cho mạch cần theo dõi và các hạt chạy trong lòng mạch. Khi đổi từ cơ chế 2D sang `anatomy_3d`, bỏ `anatomy` và `beats` cấp cảnh, khai mốc 3D trong `anatomy3d.beats`.

`zoom_chain` là thứ tự tên bậc trên thanh zoom. `beats` tăng nghiêm ngặt theo `line` và `tier` phải có trong `zoom_chain`. Nếu thiếu beat ở dòng 1 thì cảnh bắt đầu bằng bậc đầu tiên. Mỗi bậc khai trong chuỗi cần được dùng và có ít nhất 2 giây lời đọc. Chỉ khai `histology` và `glycogen` khi hình ở mốc đó cần chúng. `glycogen` nhận `deplete`, `steady` hoặc `replete`. Mỗi `flow` cần `vessel`, `particles` và `line`. Mỗi nhãn cần `anchor`, `text` và `line`. Trường tùy chọn `view` (`azimuth_deg` trong `-90..90`, dương = xoay sang trái bệnh nhân / hướng LAO; `elevation_deg` trong `-30..30`; mặc định `0/0` nhìn thẳng) chỉ dùng khi quan hệ trước–sau giữa hai cấu trúc bị che nếu nhìn thẳng.

Các đoạn YAML dưới đây dùng nguyên lời trong `script/script.yaml` của PYH-001 revision `003`, với ngắt dòng để đặt mốc. Ghép các trường này vào cảnh tương ứng và điền phần còn lại của `Scene` theo storyboard hiện hành. Dùng timing của revision đang làm để kiểm lại mốc, tỷ lệ 3D và chỗ chuyển về 2D.

## Ví dụ 1 — S03–S04, gan và vỏ thận

S03 đi từ vị trí trong cơ thể tới gan và tiểu thùy. S04 chọn mặt cắt dọc thận để bộc lộ vỏ thận, có dòng hạt trong tĩnh mạch cửa để minh họa đường vào gan. Giữ đúng đích của dòng hạt khi dựng hình. Câu cuối S04 chuyển về chuyện bát cơm, nên chọn điểm trở lại 2D phù hợp với ranh giới cảnh mà revision cho phép.

```yaml
- id: S03
  script_line_id: N03
  narration: |-
    Có một chỗ dễ nghĩ nhầm: đường trong cơ thể không chỉ đến từ bữa ăn.
    Khi nhịn kéo dài và kho đường dự trữ đã cạn, cơ thể vẫn có thể tạo đường từ nguyên liệu khác.
    Gan là nơi chính làm việc này; phần vỏ thận cũng góp một phần nhỏ hơn.
  visual: anatomy_3d
  anatomy3d:
    template: organ_zoom
    organs: [liver, kidney_left, kidney_right]
    zoom_chain: [Cơ thể, Gan, Tiểu thùy gan]
    beats:
      - {line: 1, tier: Cơ thể}
      - {line: 2, tier: Gan}
      - {line: 3, tier: Tiểu thùy gan, histology: hepatic_lobule, glycogen: deplete}
    labels:
      - {line: 2, anchor: liver, text: Gan}
- id: S04
  script_line_id: N04
  narration: |-
    Gan và phần vỏ thận có thể dùng những nguyên liệu như
    glycerol, lactate và một số axit amin để làm ra đường.
    Nghĩa là khi kho đường cạn, cơ thể còn có cách tạo đường mới.
    Chỉ nhìn lượng cơm vừa bớt trong bát, bạn chưa biết hết nguồn đường bên trong cơ thể.
  visual: anatomy_3d
  anatomy3d:
    template: organ_cutaway
    organs: [kidney_left, liver]
    zoom_chain: [Cơ thể, Vỏ thận]
    beats:
      - {line: 1, tier: Cơ thể}
      - {line: 3, tier: Vỏ thận}
    flows:
      - {line: 2, vessel: portal_vein, particles: [glycerol, lactate, amino_acid]}
    labels:
      - {line: 2, anchor: portal_vein, text: Tĩnh mạch cửa}
      - {line: 3, anchor: kidney_cortex_l, text: Vỏ thận}
```

## Ví dụ 2 — S09, cơ và axit amin

Đi từ bắp tay và bắp chân vào bó sợi cơ. Mốc dòng 3 đặt hạt axit amin theo câu đang đọc. Giữ chữ “Axit amin” nếu dùng lại neo `amino_stream` ở cảnh khác.

```yaml
- id: S09
  script_line_id: N09
  narration: |-
    Bạn nghĩ đến cơ là nghĩ đến bắp tay, bắp chân.
    Bên trong khối cơ ấy, quá trình làm ra protein vẫn diễn ra.
    Ở người mắc ung thư, quá trình này còn đáp ứng với axit amin từ thức ăn.
    Đó là lý do mình vẫn phải bàn đến nguồn đạm trong bữa ăn.
  visual: anatomy_3d
  anatomy3d:
    template: muscle_zoom
    organs: [biceps_brachii, gastrocnemius]
    zoom_chain: [Khối cơ, Bó sợi cơ]
    beats:
      - {line: 1, tier: Khối cơ}
      - {line: 2, tier: Bó sợi cơ, histology: muscle_fascicle}
    flows:
      - {line: 3, vessel: brachial_artery, particles: [amino_acid]}
    labels:
      - {line: 2, anchor: muscle_cut, text: Bó sợi cơ}
      - {line: 3, anchor: amino_stream, text: Axit amin}
```
