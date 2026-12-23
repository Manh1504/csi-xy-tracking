"""Planar calibration. Coordinates are measured floor meters, not pixel distances."""
import math
import numpy as np

def _positive(v, maximum):
    if isinstance(v, bool) or not isinstance(v, (int,float)) or not math.isfinite(v) or not 0 < v <= maximum:
        raise ValueError("Invalid physical dimensions")
    return float(v)

def _cross(a,b):
    return a[0]*b[1]-a[1]*b[0]

def _convex(p):
    cross = [_cross(p[(i+1)%4]-p[i],p[(i+2)%4]-p[(i+1)%4]) for i in range(4)]
    return min(cross)>1e-8 or max(cross)<-1e-8

class Geometry:
    def __init__(self, image_size, points, width_m, depth_m, calibration_id):
        if len(image_size)!=2 or any(type(v)!=int or not 1<=v<=16384 for v in image_size):
            raise ValueError("Invalid image size")
        self.size = list(image_size)
        self.width = _positive(width_m,1000)
        self.depth = _positive(depth_m,1000)
        self.pixel = np.asarray(points, dtype=np.float64)
        if self.pixel.shape!=(4,2) or not np.isfinite(self.pixel).all():
            raise ValueError("Four finite floor points required")
        if (self.pixel<0).any() or (self.pixel>=np.array(self.size)).any():
            raise ValueError("Point outside image")
        normalized=self.pixel/np.array(self.size)
        if not _convex(normalized):
            raise ValueError("Click four corners in perimeter order A B C D")
        area=abs(sum(_cross(normalized[i],normalized[(i+1)%4]) for i in range(4)))/2
        if area<0.001:
            raise ValueError("ROI is too small")
        target=np.array([[0,0],[1,0],[1,1],[0,1]],dtype=float)
        A=[]; b=[]
        for (u,v),(x,y) in zip(normalized,target):
            A.extend([[u,v,1,0,0,0,-u*x,-v*x],[0,0,0,u,v,1,-u*y,-v*y]])
            b.extend([x,y])
        if np.linalg.cond(A)>1e6:
            raise ValueError("Degenerate calibration")
        self.H=np.append(np.linalg.solve(A,b),1).reshape(3,3)
        self.id=calibration_id
        for uv,xy in zip(self.pixel,target):
            actual=self.project(*uv)
            if actual is None or not np.allclose(actual,xy*[self.width,self.depth],atol=1e-5):
                raise ValueError("Invalid anchor fit")
    def project(self,u,v):
        if not math.isfinite(u) or not math.isfinite(v):
            return None
        uv=np.array([u,v])/self.size
        q=self.H@np.array([*uv,1.])
        if abs(q[2])<1e-10:
            return None
        x,y=q[:2]/q[2]
        if not np.isfinite([x,y]).all() or not (-1e-8<=x<=1+1e-8 and -1e-8<=y<=1+1e-8):
            return None
        return float(np.clip(x,0,1)*self.width),float(np.clip(y,0,1)*self.depth)
    def document(self):
        return dict(calibration_id=self.id,image_size=self.size,points=self.pixel.tolist(),
                    width_m=self.width,depth_m=self.depth,coordinate_unit="meter",calibration_status="test")
    @classmethod
    def from_document(cls,doc):
        return cls(doc["image_size"],doc["points"],doc["width_m"],doc["depth_m"],doc["calibration_id"])
