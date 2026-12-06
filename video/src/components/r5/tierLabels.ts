export const R5_TIER_LABELS_VI: Readonly<Record<string, string>> = {
  body: 'Toàn thân',
  system: 'Hệ cơ quan',
  organ: 'Cơ quan',
  anatomy: 'Giải phẫu',
  physiology: 'Sinh lý',
  tissue: 'Mô',
  lobule: 'Tiểu thùy',
  tubule: 'Ống thận',
  vessel: 'Mạch máu',
  wall: 'Thành mạch',
  endothelium: 'Nội mô',
  cell: 'Tế bào',
  cellular: 'Tế bào',
  subcellular: 'Dưới tế bào',
  pathway: 'Con đường chuyển hóa',
  mechanism: 'Cơ chế',
  molecule: 'Phân tử',
  molecular: 'Phân tử',
  crystal: 'Tinh thể',
  clinical: 'Lâm sàng',
  evidence: 'Bằng chứng',
  population: 'Quần thể',
};

export const localizeTierLabel = (value: string): string => {
  const trimmed = value.trim();
  if (!trimmed) {
    return '';
  }
  const normalized = trimmed.toLowerCase().replace(/[\s-]+/g, '_');
  return Object.prototype.hasOwnProperty.call(R5_TIER_LABELS_VI, normalized)
    ? R5_TIER_LABELS_VI[normalized]
    : trimmed;
};
