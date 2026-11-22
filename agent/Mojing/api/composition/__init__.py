"""Mojing 业务依赖的应用级组合根（Composition Root），负责统一装配各层组件。"""

from Mojing.api.composition.container import AppContainer, build_container

__all__ = ["AppContainer", "build_container"]
