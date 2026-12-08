import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

MAX_BYTES = 5_000_000
MAX_PIXELS = 16_000_000
PDF_MIME = 'application/pdf'
MIME_EXTENSIONS = {'image/jpeg': 'jpg', 'image/png': 'png', PDF_MIME: 'pdf'}


def prepare_receipt(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
        raise ValueError('Envie um comprovante JPEG, PNG ou PDF de até 5 MB.')
    stripped = data.lstrip(b'\xef\xbb\xbf \t\r\n\x0b\x0c')
    if stripped.startswith(b'%PDF-'):
        if not re.match(rb'%PDF-[12]\.\d[\r\n]', stripped) or not stripped.rstrip().endswith(b'%%EOF'):
            raise ValueError('O PDF parece incompleto. Selecione outro arquivo.')
        return stripped, PDF_MIME, False

    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data), formats=['JPEG', 'PNG']) as image:
            if image.width * image.height > MAX_PIXELS or getattr(image, 'is_animated', False):
                raise ValueError('Envie uma foto estática de até 16 megapixels.')
            image.verify()
        with Image.open(io.BytesIO(data), formats=['JPEG', 'PNG']) as image:
            image_format = image.format
            oriented = ImageOps.exif_transpose(image)
            # A fresh image drops source metadata and keeps the receipt visible on white.
            rgba = oriented.convert('RGBA')
            clean = Image.new('RGB', rgba.size, 'white')
            clean.paste(rgba, mask=rgba.getchannel('A'))
            output = io.BytesIO()
            if image_format == 'JPEG':
                clean.save(output, format='JPEG', quality=90, optimize=True)
            else:
                clean.save(output, format='PNG', optimize=True)
            normalized = output.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError('A imagem está inválida. Selecione outro comprovante.') from exc
    if len(normalized) > MAX_BYTES:
        raise ValueError('A imagem processada ultrapassa 5 MB. Envie uma foto menor.')
    mime = 'image/jpeg' if image_format == 'JPEG' else 'image/png'
    return normalized, mime, True


def defender_executable():
    if os.name != 'nt':
        raise ValueError('A verificação de PDF usa o Microsoft Defender no Windows.')
    platform = Path(os.environ.get('ProgramData', 'C:/ProgramData')) / 'Microsoft/Windows Defender/Platform'
    candidates = sorted(platform.glob('*/MpCmdRun.exe'),
                        key=lambda path: [int(part) for part in re.findall(r'\d+', path.parent.name)],
                        reverse=True)
    candidates.append(Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Windows Defender/MpCmdRun.exe')
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ValueError('Microsoft Defender indisponível. O PDF continua em quarentena.')


def verify_pdf(data):
    executable = defender_executable()
    with tempfile.TemporaryDirectory(prefix='newtech-scan-') as directory:
        path = Path(directory) / 'comprovante.pdf'
        path.write_bytes(data)
        try:
            result = subprocess.run(
                [str(executable), '-Scan', '-ScanType', '3', '-File', str(path), '-DisableRemediation'],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=45, check=False, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError('A verificação do Defender falhou. O PDF continua em quarentena.') from exc
        if result.returncode != 0:
            raise ValueError(f'O Defender não liberou o PDF (código {result.returncode}). O arquivo continua em quarentena.')
        try:
            structure = subprocess.run(
                [sys.executable, '-I', str(Path(__file__).resolve()), str(path)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10, check=False, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError('A análise estrutural do PDF falhou. O arquivo continua em quarentena.') from exc
        if structure.returncode != 0:
            raise ValueError('Use um PDF simples, sem senha, links ou formulários, com até 50 páginas. Verifique também a instalação das dependências. O arquivo continua em quarentena.')


def check_pdf_structure(path):
    from pypdf import PdfReader  # type: ignore[import]

    with path.open('rb') as stream:
        reader = PdfReader(stream, strict=True)
        if reader.is_encrypted:
            return False
        root = reader.root_object
        if any(key in root for key in ('/OpenAction', '/AA', '/AcroForm', '/Names', '/JS')):
            return False
        if not 1 <= len(reader.pages) <= 50:
            return False
        return all('/AA' not in page and '/Annots' not in page for page in reader.pages)


if __name__ == '__main__':
    sys.exit(0 if len(sys.argv) == 2 and check_pdf_structure(Path(sys.argv[1])) else 1)
