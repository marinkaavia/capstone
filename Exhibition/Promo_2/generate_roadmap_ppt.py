import os
import re
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN

# Configuration
SOURCE_FILE = r"C:\Users\MORSHED MD MONOARUL\Documents\ExamShield\FUTURE_ROADMAP.md"
OUTPUT_FILE = r"C:\Users\MORSHED MD MONOARUL\Documents\ExamShield\Exhibition\Presentation\ExamShield_Roadmap.pptx"

def create_presentation():
    prs = Presentation()
    
    # Title Slide
    title_slide_layout = prs.slide_layouts[0]
    slide = prs.slides.add_slide(title_slide_layout)
    title = slide.shapes.title
    subtitle = slide.placeholders[1]
    
    title.text = "ExamShield Future Roadmap"
    subtitle.text = "Strategic Development Plan 2025-2026+"
    
    # Customize Title
    for paragraph in title.text_frame.paragraphs:
        paragraph.font.color.rgb = RGBColor(10, 25, 47)  # Deep Navy
        paragraph.font.bold = True

    # Read Markdown content
    if not os.path.exists(SOURCE_FILE):
        print(f"Error: Source file not found at {SOURCE_FILE}")
        return

    with open(SOURCE_FILE, "r", encoding="utf-8") as f:
        lines = f.readlines()

    current_version = ""
    current_category = ""
    current_bullets = []
    
    def add_content_slide(ver, cat, bullets):
        if not bullets:
            return
            
        bullet_slide_layout = prs.slide_layouts[1]
        slide = prs.slides.add_slide(bullet_slide_layout)
        
        # Title: Version + Category
        title_shape = slide.shapes.title
        title_shape.text = f"{ver}\n{cat}"
        
        # Adjust Title Font
        for paragraph in title_shape.text_frame.paragraphs:
            paragraph.font.size = Pt(32)
            paragraph.font.color.rgb = RGBColor(10, 25, 47)

        # Content
        body_shape = slide.placeholders[1]
        tf = body_shape.text_frame
        tf.clear()  # Clear default empty paragraph

        for bullet in bullets:
            p = tf.add_paragraph()
            p.text = bullet.strip()
            p.font.size = Pt(18)
            p.space_after = Pt(10)
            
            # Check for sub-bullets (simple indentation check)
            if bullet.startswith("  -") or bullet.startswith("\t-"):
                p.level = 1

    # Parsing Logic
    for line in lines:
        line = line.strip('\n')
        
        # Version Header (H2)
        if line.startswith("## 📅") or line.startswith("## Version") or line.startswith("## 🔬") or line.startswith("## 🎯") or line.startswith("## 🌐") or line.startswith("## 💼") or line.startswith("## 🎓"):
            # If we were building a category, save it
            if current_category and current_bullets:
                add_content_slide(current_version, current_category, current_bullets)
                current_bullets = []
                current_category = ""
            
            current_version = line.replace("## ", "").strip()
            continue

        # Category Header (H3)
        if line.startswith("### "):
            # Save previous category
            if current_category and current_bullets:
                add_content_slide(current_version, current_category, current_bullets)
                current_bullets = []
            
            current_category = line.replace("### ", "").strip()
            continue

        # Bullets
        if line.strip().startswith("- "):
            # Clean up markdown bolding
            cleaned_line = line.replace("**", "").replace("- [ ]", "").replace("- ", "", 1).strip()
            if current_category:
                current_bullets.append(cleaned_line)
            # Handle top level bullets if no category (unlikely in this file but good for robustness)
            elif current_version and not current_category:
                 # treat version as category for these loose bullets
                 pass 
        
        # Sub-bullets (indented)
        elif line.strip().startswith("  -") or line.strip().startswith("\t-"):
             # Clean up
             cleaned_line = line.replace("**", "").replace("- ", "", 1).strip()
             if current_bullets:
                 # Store as a sub-bullet string marker that add_content_slide can recognize?
                 # Or just append. My add_content_slide logic uses indentation detection on the string passed?
                 # Actually, let's keep the original indentation in the string for the parser to handle
                 current_bullets.append("  " + cleaned_line)

    # Add the last one
    if current_category and current_bullets:
        add_content_slide(current_version, current_category, current_bullets)

    # Save
    prs.save(OUTPUT_FILE)
    print(f"Presentation saved to: {OUTPUT_FILE}")

if __name__ == "__main__":
    try:
        create_presentation()
    except ImportError:
        print("Error: python-pptx library is missing. Installing...")
        os.system("pip install python-pptx")
        create_presentation()
    except Exception as e:
        print(f"An error occurred: {e}")
