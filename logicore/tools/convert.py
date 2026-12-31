import os
from typing import Optional
from pydantic import BaseModel, Field
from .base import BaseTool, ToolResult
from .filesystem import validate_path
from ..document import get_handler

class ConvertDocumentParams(BaseModel):
    input_path: str = Field(..., description="Absolute path to the input document.")
    output_path: str = Field(..., description="Absolute path to the output document. Extension determines the format.")

class ConvertDocumentTool(BaseTool):
    name = "convert_document"
    description = "Convert a document from one format to another (e.g., PDF to DOCX, DOCX to HTML). Uses Pandoc where applicable."
    args_schema = ConvertDocumentParams

    def run(self, input_path: str, output_path: str) -> ToolResult:
        try:
            ok_in, err_in = validate_path(input_path)
            if not ok_in:
                return ToolResult(success=False, error=err_in)
            ok_out, err_out = validate_path(output_path)
            if not ok_out:
                return ToolResult(success=False, error=err_out)
            real_in = os.path.realpath(input_path)
            real_out = os.path.realpath(output_path)
            handler = get_handler(real_in)
            handler.convert_to(real_out)
            return ToolResult(success=True, content=f"Successfully converted {input_path} to {output_path}")
        except Exception as e:
            return ToolResult(success=False, error=str(e))
