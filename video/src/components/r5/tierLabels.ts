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

export const isInternalTierKeyOrSlug = (value: string): boolean => {
  const trimmed = value.trim();
  if (!trimmed) {
    return true;
  }
  if (/[^\x00-\x7F]/.test(trimmed)) {
    return false;
  }
  if (/\.(png|jpe?g|svg|webp|mp4|json|ya?ml)$/i.test(trimmed)) {
    return true;
  }
  if (/^[a-z0-9]+([_-][a-z0-9]+)+$/i.test(trimmed)) {
    return true;
  }
  return /^[a-z][a-z0-9_]*$/.test(trimmed);
};

export const resolveApprovedTierLabel = (value: string): string | null => {
  const trimmed = value.trim();
  if (!trimmed) {
    return null;
  }
  const normalized = trimmed.toLowerCase().replace(/[\s-]+/g, '_');
  if (Object.prototype.hasOwnProperty.call(R5_TIER_LABELS_VI, normalized)) {
    return R5_TIER_LABELS_VI[normalized];
  }
  if (isInternalTierKeyOrSlug(trimmed)) {
    return null;
  }
  return trimmed;
};

export const localizeTierLabel = (value: string): string =>
  resolveApprovedTierLabel(value) ?? '';
