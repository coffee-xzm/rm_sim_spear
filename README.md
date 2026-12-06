# rm_sim_spear

rm场景下的视觉与物理仿真 尝试
基于spear使用python编排仿真逻辑与管线，使用ue5做视觉渲染与场景管理，使用mujoco做物理后端

最初的需求是生成照片级真实仿真数据与物理逻辑闭环，但尝试后考虑到复杂性等，以及我的垃圾显卡经常爆显存，11月初就停止开发了（
(不过当时的我和dsv4都很菜，ue5和blender都不太会用，说不定之后这条路线能有不错的效果……)

之后考虑将数据生成与物理闭环解耦。也许会尝试用blender+sam3等迁移已有数据集
伺服闭环与sil等可能只基于mujoco
slam方面可能会考虑3dgs+物理引擎之类的

### 当前效果

https://github.com/user-attachments/assets/50d758a6-750b-4452-9346-7562be8e5cef

