import { DownloadOutlined } from '@ant-design/icons';
import { Button, message } from 'antd';
import { useState } from 'react';
import { getApiErrorMessage } from '../api/errorMessage';
import { downloadIssueArchive, resolveDownloadFilename } from '../api/exports';
import { useAuth } from '../contexts/AuthContext';

/** 历史期数和物流列表使用同一份含收件信息的打包文件。 */
export function IssueArchiveButton({ issueId, compact }: { issueId: number | null; compact?: boolean }) {
  const { canExportSensitive } = useAuth();
  const [loading, setLoading] = useState(false);
  if (!canExportSensitive || issueId == null) return null;

  const download = async () => {
    setLoading(true);
    try {
      const { data, headers } = await downloadIssueArchive(issueId);
      const link = document.createElement('a');
      link.download = resolveDownloadFilename(headers['content-disposition'], `issue_${issueId}.zip`);
      link.href = URL.createObjectURL(data);
      try {
        link.click();
      } finally {
        URL.revokeObjectURL(link.href);
      }
    } catch (error) {
      message.error(getApiErrorMessage(error, '打包导出失败，请核对发货明细和印数'));
    } finally {
      setLoading(false);
    }
  };

  return (
    <Button
      size="small"
      type="text"
      aria-label="打包导出报数和发货明细"
      title="打包导出报数和发货明细"
      icon={<DownloadOutlined />}
      loading={loading}
      onClick={event => {
        event.stopPropagation();
        void download();
      }}
    >
      {compact ? null : '导出'}
    </Button>
  );
}
