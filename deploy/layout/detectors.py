"""Four pinned layout models, with their decoded coordinates captured before local policy."""

from importlib.metadata import version
import os

import numpy as np
from PIL import Image


PP_NAMES = (
    "paragraph_title","image","text","number","abstract","content","figure_title","formula",
    "table","table_title","reference","doc_title","footnote","header","algorithm","footer",
    "seal","chart_title","chart","formula_number","header_image","footer_image","aside_text",
)


class Small:
    def __init__(self, model):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.engine = ort.InferenceSession(str(model),providers=["CPUExecutionProvider"],sess_options=opts)
        self.names = [item.name for item in self.engine.get_inputs()]
        self.runtime = f"onnxruntime {ort.__version__} CPU"

    def detect(self,image):
        values = np.asarray(image.resize((480,480),Image.Resampling.BILINEAR),np.float32)
        mean = np.array([.485,.456,.406],np.float32)
        sd = np.array([.229,.224,.225],np.float32)
        normalized = ((values/np.float32(255)-mean)/sd).transpose(2,0,1)[None].copy()
        w,h = image.size
        data = {"image":normalized, "scale_factor":np.array([[480/h,480/w]],np.float32),
                "im_shape":np.array([[480,480]],np.float32)}
        output = self.engine.run(None,{name:data[name] for name in self.names})
        rows = next(value for value in output if value.ndim==2 and value.shape[-1]==6)
        return [{"label":PP_NAMES[int(label)],"score":float(score),"raw_bbox":list(map(float,box))}
                for label,score,*box in rows if 0<=int(label)<len(PP_NAMES)]


class Large:
    def __init__(self,model):
        os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"]="True"
        os.environ["FLAGS_use_mkldnn"]="0"
        from paddleocr import LayoutDetection

        self.engine = LayoutDetection(model_name="PP-DocLayout-L",model_dir=str(model),device="cpu",
                                      enable_mkldnn=False,cpu_threads=1)
        self.runtime = f"paddleocr {version('paddleocr')}, paddlex {version('paddlex')}, paddle {version('paddlepaddle')}"

    def detect(self,image):
        result, = self.engine.predict(input=np.asarray(image)[:,:,::-1].copy(),threshold=.01)
        return [{"label":str(raw["label"]),"score":float(raw["score"]),
                 "raw_bbox":list(map(float,raw["coordinate"]))} for raw in result["boxes"]]


class TransformersLayout:
    def __init__(self,model,is_v4):
        import torch
        import transformers

        torch.set_num_threads(1)
        torch.set_num_interop_threads(1)
        self.torch = torch
        self.is_v4 = is_v4
        self.processor = transformers.AutoImageProcessor.from_pretrained(model,local_files_only=True,
                                                                        trust_remote_code=False)
        self.engine = transformers.AutoModelForObjectDetection.from_pretrained(
            model,local_files_only=True,trust_remote_code=False).to("cpu").eval()
        self.runtime = f"transformers {transformers.__version__}, torch {torch.__version__}"

    def detect(self,image):
        inputs = self.processor(images=image,return_tensors="pt")
        with self.torch.inference_mode():
            output = self.engine(**inputs)
        result, = self.processor.post_process_object_detection(output,threshold=.01,target_sizes=[image.size[::-1]])
        objects = [{"label":str(self.engine.config.id2label[label.item()]),"score":score.item(),
                    "raw_bbox":box.tolist()} for label,score,box in
                   zip(result["labels"],result["scores"],result["boxes"],strict=True)]
        if self.is_v4:
            for obj, polygon in zip(objects,result["polygon_points"],strict=True):
                obj["decoded_polygon"] = polygon.tolist()
        tensor = output.pred_boxes.detach().cpu().numpy()
        return objects, {"normalized_model_pred_boxes":tensor.tolist(),
                         "logits_shape":list(output.logits.shape)}
