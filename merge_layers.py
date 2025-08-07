import fitz  # PyMuPDF
import os
from pathlib import Path

# Optional directories for standalone use
INPUT_DIR = Path(__file__).parent / 'input'
OUTPUT_DIR = Path(__file__).parent / 'output'

def ensure_dirs():
    """Create input and output directories if they don't exist"""
    INPUT_DIR.mkdir(exist_ok=True)
    OUTPUT_DIR.mkdir(exist_ok=True)

def merge_and_purge_layers(input_pdf_path, output_pdf_path, global_layer_names=None):
    """
    Merges page-specific OCGs (layers) into a single, document-wide OCG for each
    layer name and then purges the old, page-specific OCGs from the document's
    layer list for a clean result.
    
    Args:
        input_pdf_path (str): Path to input PDF file
        output_pdf_path (str): Path where processed PDF will be saved
        global_layer_names (list): List of layer names to use. If empty, auto-detect.
    
    Returns:
        bool: True if successful, False otherwise
    """
    if global_layer_names is None:
        global_layer_names = []
    try:
        doc = fitz.open(input_pdf_path)
        print(f"Successfully opened PDF with {doc.page_count} pages")
        
        # Debug the OCGs object type
        ocgs = doc.get_ocgs()
        print(f"OCGs type: {type(ocgs)}")
    except Exception as e:
        print(f"Error opening PDF: {e}")
        return False

    global_ocg_xrefs = {}
    all_existing_ocgs = doc.get_ocgs()
    
    # Handle different PyMuPDF versions and return formats for all_existing_ocgs
    if not isinstance(all_existing_ocgs, dict):
        print("Warning: OCGs format is not a dictionary. Converting to compatible format.")
        ocg_dict = {}
        try:
            if isinstance(all_existing_ocgs, list):
                for i, ocg in enumerate(all_existing_ocgs):
                    if isinstance(ocg, tuple) and len(ocg) > 0:
                        ocg_dict[i] = {'name': ocg[0]}
                    elif hasattr(ocg, 'name'):
                        ocg_dict[i] = {'name': ocg.name}
                    elif isinstance(ocg, str):
                        ocg_dict[i] = {'name': ocg}
            all_existing_ocgs = ocg_dict
        except Exception as e:
            print(f"Error converting OCGs format: {e}")
            return False
    
    # If no global layer names provided, auto-detect them from the document
    if not global_layer_names:
        # Get all layer names from the document
        layer_names = [info.get('name', '') for info in all_existing_ocgs.values() if info.get('name')]
        
        # Use a dictionary to maintain order of first appearance while ensuring uniqueness
        unique_names = {}
        
        print("\nAnalyzing document layers...")
        for name in layer_names:
            # Skip empty names
            if not name:
                continue
                
            # If it's a page-specific layer (contains "Page X"), find the base name
            if "Page" in name:
                # Find the base name by removing the page-specific part
                base_name = name.split("Page")[0].strip()
            else:
                base_name = name
                
            # Adding to dict with value None - we only care about keys and their insertion order
            if base_name not in unique_names:
                unique_names[base_name] = None
        
        # Convert dict keys to list to preserve order of first appearance
        global_layer_names = list(unique_names.keys())
        print("\nDetected global layer names:")
        for name in global_layer_names:
            print(f"  - {name}")
    
    # Debug: Print all existing layer names
    print("\nExisting layers in document:")
    for ocg_xref, ocg_info in all_existing_ocgs.items():
        print(f"Layer: '{ocg_info.get('name')}' (xref: {ocg_xref})")
    
    for name in global_layer_names:
        found_global = False
        for ocg_xref, ocg_info in all_existing_ocgs.items():
            layer_name = ocg_info.get('name', '')
            if layer_name == name:
                global_ocg_xrefs[name] = ocg_xref
                found_global = True
                print(f"Found existing layer: '{name}' (xref: {ocg_xref})")
                break
        
        if not found_global:
            new_ocg_xref = doc.add_ocg(name, on=True)
            global_ocg_xrefs[name] = new_ocg_xref
            print(f"Created new global OCG for '{name}' with xref {new_ocg_xref}")

    for page in doc:
        current_doc_ocgs = doc.get_ocgs()
        
        for desired_name in global_layer_names:
            ocgs_to_reassign = []
            
            for ocg_xref, ocg_info in current_doc_ocgs.items():
                layer_name = ocg_info.get('name', '')
                if layer_name:
                    # Check if this layer should be merged into our global layer
                    is_matching_layer = (
                        layer_name == desired_name or  # Exact match
                        (desired_name in layer_name and   # Contains the name
                         any(f"Page {i}" in layer_name for i in range(1, 100)))  # Page-specific version
                    )
                    if is_matching_layer and layer_name != desired_name:
                        print(f"Found matching layer to merge: '{layer_name}' -> '{desired_name}'")
                        ocgs_to_reassign.append(ocg_xref)
            
            if ocgs_to_reassign:
                global_ocg_xref = global_ocg_xrefs[desired_name]
                print(f"Reassigning content on page {page.number + 1} for '{desired_name}'...")
                
                for item in page.get_xobjects():
                    xobj_xref = item[0]
                    if doc.get_oc(xobj_xref) in ocgs_to_reassign:
                        doc.set_oc(xobj_xref, global_ocg_xref)

    # Use the correct, modern PyMuPDF properties and methods
    # Get the OCG configuration dictionary
    ocg_config = doc.get_ocgs()
    if ocg_config:
        # Build our new OCGs array with only the global layers
        ocgs_array = []
        for name in global_layer_names:
            if name in global_ocg_xrefs:
                ocgs_array.append(f"{global_ocg_xrefs[name]} 0 R")
                
        # By setting a new OCProperties dictionary with only our global layers,
        # the old layers will be garbage collected when we save with clean=True

        # Update the OCProperties dictionary
        ocgs_str = f"<</OCGs[{' '.join(ocgs_array)}]/D<</Order[{' '.join(ocgs_array)}]/ON[{' '.join(ocgs_array)}]/ListMode/VisiblePages>>>>"
        doc.xref_set_key(doc.pdf_catalog(), "OCProperties", ocgs_str)
                    
        print("\nSuccessfully purged old OCGs from the document's OCProperties dictionary.")
    else:
        print("\nWarning: No /OCProperties dictionary found. No purge action taken.")

    doc.save(output_pdf_path, garbage=3, clean=True)
    doc.close()

    print(f"\nSuccessfully processed PDF. New file saved to: {output_pdf_path}")
    print("Please check the 'Layers' panel in Adobe Acrobat Reader to confirm the result.")
    return True

if __name__ == '__main__':
    # When run as a script, use the input/output directories
    ensure_dirs()
    
    # List all PDF files in the input directory
    input_pdfs = list(INPUT_DIR.glob('*.pdf'))
    
    if not input_pdfs:
        print(f"\nNo PDF files found in {INPUT_DIR}")
        print(f"Please place your PDF files in the 'input' folder and run the script again.")
        exit(1)

    # Process each PDF file found in the input directory
    for input_path in input_pdfs:
        # Create output filename by appending _layers_clean before the extension
        output_filename = input_path.stem + '_layers_clean' + input_path.suffix
        output_path = OUTPUT_DIR / output_filename

        print(f"\nProcessing: {input_path.name}")
        print(f"Output will be saved as: {output_path.name}")

        # Let the function auto-detect the global layer names
        merge_and_purge_layers(str(input_path), str(output_path), [])
