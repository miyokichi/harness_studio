from io import BytesIO


def pptx_bytes(draft):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches, Pt

    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(12), Inches(7)
    for number, page in enumerate(draft["pages"], 1):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        title = slide.shapes.add_textbox(Inches(.6), Inches(.35), Inches(11), Inches(.7))
        title.text_frame.paragraphs[0].text = f"組み換えハーネス実験  /  {number}"
        title.text_frame.paragraphs[0].font.size = Pt(28)
        offset = 0
        for i in page:
            start = Inches(5) * offset // draft["capacity"]
            offset += draft["heights"][i]
            end = Inches(5) * offset // draft["capacity"]
            box = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(.6), Inches(1.4) + start,
                                         Inches(10.8), end - start)
            box.fill.solid()
            box.fill.fore_color.rgb = RGBColor.from_string("244B65")
            box.line.color.rgb = RGBColor.from_string("FFFFFF")
            box.text = draft["titles"][i]
            box.text_frame.paragraphs[0].font.size = Pt(20)
    target = BytesIO()
    deck.save(target)
    return target.getvalue()
