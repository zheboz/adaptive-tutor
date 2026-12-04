from io import BytesIO
import unittest
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader, PdfWriter

from tests.test_pdf_preview import make_pdf
from tutor.llm import LLMError
from tutor.materials import transcribe
from tutor.materials.ingest import read_pdf_pages


def picture_pdf(count: int) -> bytes:
    """Pages that are only pictures, like slides printed as images."""
    images = [Image.new("RGB", (200, 260), (255 - 40 * n, 255, 255)) for n in range(count)]
    buffer = BytesIO()
    images[0].save(buffer, format="PDF", save_all=True, append_images=images[1:])
    return buffer.getvalue()


def mixed_pdf() -> bytes:
    """Page 1 has text, page 2 is a picture, page 3 is blank."""
    writer = PdfWriter()
    text = PdfReader(BytesIO(make_pdf("A loop repeats its body while the condition stays true, then exits."))).pages[0]
    writer.add_page(text)
    writer.add_page(PdfReader(BytesIO(picture_pdf(1))).pages[0])
    writer.add_blank_page(width=300, height=400)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class PagesToReadTest(unittest.TestCase):
    def test_only_pictures_without_text_are_read(self):
        data = mixed_pdf()
        pages = read_pdf_pages(data)
        self.assertEqual(transcribe.pages_to_read(data, pages), [2])

    def test_a_text_pdf_needs_no_reading(self):
        data = make_pdf("Variables hold values that change as the program runs.", "Loops repeat a block of code.")
        self.assertEqual(transcribe.pages_to_read(data, read_pdf_pages(data)), [])

    def test_a_page_with_a_few_words_keeps_its_text(self):
        # A title slide: short, but its words can be extracted, so the model is not asked.
        data = make_pdf("Week 2", "")
        self.assertEqual(transcribe.pages_to_read(data, read_pdf_pages(data)), [])


class ReadImagesTest(unittest.TestCase):
    def test_pictures_become_text_marked_transcribed(self):
        data = mixed_pdf()
        pages = read_pdf_pages(data)
        progress = []
        with patch.object(transcribe, "transcribe", return_value="Gaussian and derivative\n(1/2)[1 0 -1]") as read:
            result = transcribe.read_images(data, pages, lambda done, total: progress.append((done, total)))
        read.assert_called_once()
        self.assertTrue(read.call_args.args[0].startswith(b"\x89PNG"))
        self.assertEqual([page.transcribed for page in result], [False, True, False])
        self.assertEqual(result[1].text, "Gaussian and derivative\n(1/2)[1 0 -1]")
        self.assertEqual(result[0].text, pages[0].text)
        self.assertEqual(progress, [(0, 1), (1, 1)])

    def test_one_failed_page_keeps_the_others(self):
        data = picture_pdf(3)
        pages = read_pdf_pages(data)
        replies = {1: "Slide one", 2: LLMError("OpenAI returned HTTP 500."), 3: "Slide three"}

        def fake(png):
            number = fake.calls = getattr(fake, "calls", 0) + 1
            reply = replies[number]
            if isinstance(reply, Exception):
                raise reply
            return reply

        with patch.object(transcribe, "WORKERS", 1), patch.object(transcribe, "transcribe", side_effect=fake):
            result = transcribe.read_images(data, pages)
        self.assertEqual([page.transcribed for page in result], [True, False, True])
        self.assertEqual(result[1].error, "The picture on this page could not be read.")

    def test_all_pages_failing_raises(self):
        data = picture_pdf(2)
        with patch.object(transcribe, "transcribe", side_effect=LLMError("OpenAI rejected the credentials.")):
            with self.assertRaises(LLMError):
                transcribe.read_images(data, read_pdf_pages(data))

    def test_nothing_to_read_makes_no_call(self):
        data = make_pdf("Variables hold values that change as the program runs.")
        pages = read_pdf_pages(data)
        with patch.object(transcribe, "transcribe") as read:
            self.assertEqual(transcribe.read_images(data, pages), pages)
        read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
