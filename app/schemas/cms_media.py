from pydantic import BaseModel, Field


class CMSImageUpload(BaseModel):
    data_url: str = Field(max_length=7_000_000)


class CMSImageResult(BaseModel):
    url: str
