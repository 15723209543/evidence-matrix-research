import io
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

COMMIT = 'e86a86e3f0bcd5dac5ad63a6050a40fa55c17c2d'
URL = 'https://codeload.github.com/15723209543/evidence-matrix-research/zip/'+COMMIT
ROOT = Path(__file__).resolve().parent


def sync_original_repository():
    print('正在下载原始仓库固定版本：'+COMMIT)
    with urllib.request.urlopen(URL, timeout=90) as response:
        raw = response.read(50*1024*1024+1)
    if len(raw)>50*1024*1024:
        raise ValueError('归档超过限制')
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        base=Path(temp)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            for info in z.infolist():
                parts=Path(info.filename).parts
                if not parts or '..' in parts or Path(info.filename).is_absolute() or '\\' in info.filename:
                    raise ValueError('归档路径异常')
            z.extractall(base)
        source=next(base.iterdir())
        if not (source/'scripts/entrypoints/run_research.py').is_file():
            raise ValueError('原始入口缺失')
        target=ROOT/'original'
        if target.exists():
            raise ValueError('original 已存在。为避免覆盖原代码，请先备份并移走该文件夹。')
        shutil.move(str(source),str(target))
    print('同步完成。重启网站后可选择仓库原版指标引擎。')


if __name__=='__main__':
    sync_original_repository()
