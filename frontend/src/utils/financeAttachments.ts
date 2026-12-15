import { message } from 'antd';

// 与后端 MAX_ATTACHMENT_BYTES 对齐，前端先行拦截超大文件。
export const MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024;
export const INVOICE_ATTACHMENT_ACCEPT = '.pdf,.jpg,.jpeg,.png';

export function validateInvoiceAttachment(file: File, label = '电子发票'): boolean {
  const suffix = file.name.includes('.') ? `.${file.name.split('.').pop()?.toLowerCase()}` : '';
  if (!['.pdf', '.jpg', '.jpeg', '.png'].includes(suffix)) {
    message.error(`${label}仅支持 PDF / JPG / PNG`);
    return false;
  }
  if (file.size > MAX_ATTACHMENT_BYTES) {
    message.error(`${label}不能超过 20MB`);
    return false;
  }
  return true;
}
