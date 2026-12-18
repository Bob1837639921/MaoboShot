import re
from dataclasses import dataclass
from math import ceil, floor


OCR_PADDING = 20
_TEXT_CHAR_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u0400-\u04FF\u3040-\u30FF\uAC00-\uD7AF\u4e00-\u9fff]")


@dataclass(frozen=True)
class OcrRegion:
    text: str
    bounds: tuple[int, int, int, int]


def _can_merge_adjacent(prev: OcrRegion, curr: OcrRegion) -> bool:
    """仅合并同一水平行上紧邻断开的正文片段（如常规字重切到粗体导致的断行），保留独立序号徽章与远距按钮。"""
    if not _TEXT_CHAR_RE.search(prev.text) or not _TEXT_CHAR_RE.search(curr.text):
        return False
    px, py, pw, ph = prev.bounds
    cx, cy, cw, ch = curr.bounds
    if ph <= 0 or ch <= 0:
        return False
    prev_yc = py + ph / 2.0
    curr_yc = cy + ch / 2.0
    avg_h = (ph + ch) / 2.0
    if abs(prev_yc - curr_yc) > avg_h * 0.45:
        return False
    if max(ph, ch) > min(ph, ch) * 1.8:
        return False
    gap = cx - (px + pw)
    return -4 <= gap <= avg_h * 0.85


def _join_region_text(left_text: str, right_text: str) -> str:
    if not left_text:
        return right_text
    if not right_text:
        return left_text
    if ord(left_text[-1]) < 128 and ord(right_text[0]) < 128 and left_text[-1] != " " and right_text[0] != " ":
        return f"{left_text} {right_text}"
    return f"{left_text}{right_text}"


def screenshot_regions(result, width, height):
    regions = []
    for item in result:
        if not item or len(item) < 2:
            continue
        box, text = item[:2]
        if isinstance(text, (tuple, list)):
            text = text[0] if text else ""
        if not isinstance(text, str) or not text.strip():
            continue
        try:
            xs, ys = zip(*box)
            left = max(0, floor(min(xs)) - OCR_PADDING)
            top = max(0, floor(min(ys)) - OCR_PADDING)
            right = min(width, ceil(max(xs)) - OCR_PADDING)
            bottom = min(height, ceil(max(ys)) - OCR_PADDING)
        except (TypeError, ValueError, OverflowError):
            continue
        if left < right and top < bottom:
            regions.append(OcrRegion(text.strip(), (left, top, right - left, bottom - top)))

    if len(regions) <= 1:
        return tuple(regions)

    # 先按垂直中心分行，再在行内按从左到右排序并合并紧邻断片
    lines: list[list[OcrRegion]] = []
    for reg in sorted(regions, key=lambda r: r.bounds[1] + r.bounds[3] / 2.0):
        reg_yc = reg.bounds[1] + reg.bounds[3] / 2.0
        placed = False
        for line in lines:
            avg_yc = sum(m.bounds[1] + m.bounds[3] / 2.0 for m in line) / len(line)
            avg_h = sum(m.bounds[3] for m in line) / len(line)
            if abs(reg_yc - avg_yc) <= avg_h * 0.5:
                line.append(reg)
                placed = True
                break
        if not placed:
            lines.append([reg])

    merged_all: list[OcrRegion] = []
    for line in lines:
        line.sort(key=lambda r: r.bounds[0])
        merged_line = [line[0]]
        for curr in line[1:]:
            prev = merged_line[-1]
            if _can_merge_adjacent(prev, curr):
                px, py, pw, ph = prev.bounds
                cx, cy, cw, ch = curr.bounds
                nx = min(px, cx)
                ny = min(py, cy)
                nr = max(px + pw, cx + cw)
                nb = max(py + ph, cy + ch)
                merged_line[-1] = OcrRegion(
                    _join_region_text(prev.text, curr.text),
                    (nx, ny, nr - nx, nb - ny),
                )
            else:
                merged_line.append(curr)
        merged_all.extend(merged_line)

    return tuple(sorted(merged_all, key=lambda region: (region.bounds[1], region.bounds[0])))


def restore_layout(ocr_result):
    if not ocr_result:
        return ""

    parsed_items = []
    for item in ocr_result:
        if not item or len(item) < 2:
            continue
        box = item[0]
        if isinstance(item[1], (tuple, list)):
            text = item[1][0]
        else:
            text = item[1]

        if not text:
            continue

        xs = [pt[0] for pt in box]
        ys = [pt[1] for pt in box]
        x_min, x_max = min(xs), max(xs)
        y_min, y_max = min(ys), max(ys)
        y_center = (y_min + y_max) / 2.0
        height = y_max - y_min

        parsed_items.append({
            'x_min': x_min,
            'x_max': x_max,
            'y_min': y_min,
            'y_max': y_max,
            'y_center': y_center,
            'height': height,
            'text': text,
        })

    if not parsed_items:
        return ""

    # 按 y_center 排序进行分行
    parsed_items.sort(key=lambda item: item['y_center'])

    lines = []
    for item in parsed_items:
        placed = False
        for line in lines:
            avg_y_center = sum(member['y_center'] for member in line) / len(line)
            avg_height = sum(member['height'] for member in line) / len(line)

            # 如果 Y 轴中心点差值在平均高度的 60% 以内，视作同一行
            if abs(item['y_center'] - avg_y_center) < (avg_height * 0.6):
                line.append(item)
                placed = True
                break

        if not placed:
            lines.append([item])

    # 按照平均 y_center 对行进行自上而下排序
    lines.sort(key=lambda line: sum(member['y_center'] for member in line) / len(line))

    formatted_lines = []
    for line in lines:
        # 同一行内自左向右排序
        line.sort(key=lambda member: member['x_min'])

        line_text = line[0]['text']
        for i in range(1, len(line)):
            prev_text = line_text
            curr_text = line[i]['text']

            prev_char = prev_text[-1] if prev_text else ''
            curr_char = curr_text[0] if curr_text else ''

            need_space = False
            if prev_char and curr_char:
                # 如果前一个段落以西文字符结尾且当前段落以西文字符开头，增加空格
                if ord(prev_char) < 128 and ord(curr_char) < 128:
                    if prev_char != ' ' and curr_char != ' ':
                        need_space = True

            if need_space:
                line_text += " " + curr_text
            else:
                line_text += curr_text

        formatted_lines.append(line_text)

    return "\n".join(formatted_lines)


def merge_paragraphs(regions):
    """仅合并同列、同字号且上一行未结束的连续正文，跳过表格和代码。"""
    output = []
    previous = None
    for line in regions:
        x, y, w, h = line.bounds
        if previous:
            px, py, pw, ph = previous.bounds
            gap = y - py - ph
            if (0 <= gap <= ph * .65 and abs(x-px) <= ph * .6
                    and .8 * ph <= h <= 1.2 * ph and pw >= ph * 9
                    and w <= pw * 1.3 and len(previous.text) >= 14
                    and not re.search(r"[.!?。！？:：;；]|[{}=<>\/]", previous.text[-1:])
                    and not re.search(r"[{}=<>\/]|^[-•#]|^\d+[.)]", previous.text + " " + line.text)
                    and not re.match(r"[-•#]|\d+[.)]", line.text)):
                block = output.pop()
                bx, by, bw, bh = block.bounds
                left = min(x, bx)
                line_text = _join_region_text(block.text, line.text)
                output.append(OcrRegion(line_text, (left, by, max(bx+bw, x+w)-left, y+h-by)))
                previous = line
                continue
        output.append(line)
        previous = line
    return tuple(output)
