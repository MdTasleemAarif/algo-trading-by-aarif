"""Small reproducible neural ensemble. Artifacts are JSON, never executable pickle.

Two tanh layers, joint direction/return heads, block-bootstrap diversity and
calibration learned only from the chronological calibration slice.
"""
from __future__ import annotations
import numpy as np
from app.platform.contracts import TradingError


def logistic(x):
    return 1/(1+np.exp(-np.clip(x,-30,30)))


def forward(member,z):
    h1=np.tanh(z@np.asarray(member["w1"])+np.asarray(member["b1"]))
    h2=np.tanh(h1@np.asarray(member["w2"])+np.asarray(member["b2"]))
    return h2@np.asarray(member["w3"])+np.asarray(member["b3"])


def components(artifact,x):
    z=np.clip((x-np.asarray(artifact["mean"]))/np.asarray(artifact["scale"]),-10,10)
    values=np.stack([forward(m,z) for m in artifact["members"]])
    logits=values[:,:,0]
    returns=values[:,:,1]*artifact["return_scale"]+artifact["return_mean"]
    return logits,returns


def predict(artifact,x):
    logits,returns=components(artifact,x)
    weights=np.asarray(artifact["member_weights"])
    a,b=artifact["calibration"]
    return logistic(a*(weights@logits)+b),weights@returns


def fit_ensemble(x,returns,seed=731,epochs=110):
    if len(x)<60 or not np.isfinite(x).all() or not np.isfinite(returns).all():
        raise TradingError("INVALID_ENSEMBLE_TRAINING_DATA")
    labels=(returns>0).astype(float)
    if len(set(labels))<2:
        raise TradingError("SINGLE_CLASS_TRAINING_DATA")
    mean=x.mean(axis=0);scale=np.maximum(x.std(axis=0),1e-6)
    z=np.clip((x-mean)/scale,-10,10)
    rm=float(returns.mean());rs=max(float(returns.std()),0.05)
    y=(returns-rm)/rs
    members=[]
    for index in range(3):
        rng=np.random.default_rng(seed+index)
        n,d=z.shape
        params={"w1":rng.normal(0,1/np.sqrt(d),(d,16)),"b1":np.zeros(16),"w2":rng.normal(0,0.2,(16,8)),"b2":np.zeros(8),"w3":rng.normal(0,0.15,(8,2)),"b3":np.zeros(2)}
        first={k:np.zeros_like(v) for k,v in params.items()};second={k:np.zeros_like(v) for k,v in params.items()}
        # Bootstrap contiguous blocks inside the training slice only.
        block=max(4,int(np.sqrt(n)))
        sample=np.concatenate([(np.arange(block)+rng.integers(0,max(1,n-block+1))) for _ in range((n+block-1)//block)])[:n]
        step=0
        for epoch in range(epochs):
            permutation=rng.permutation(sample)
            for start in range(0,n,64):
                ids=permutation[start:start+64];batch=z[ids]
                h1=np.tanh(batch@params["w1"]+params["b1"])
                h2=np.tanh(h1@params["w2"]+params["b2"])
                output=h2@params["w3"]+params["b3"]
                error=np.column_stack((logistic(output[:,0])-labels[ids],0.3*np.clip(output[:,1]-y[ids],-5,5)))/len(ids)
                d2=(error@params["w3"].T)*(1-h2*h2)
                d1=(d2@params["w2"].T)*(1-h1*h1)
                gradients={"w3":h2.T@error,"b3":error.sum(axis=0),"w2":h1.T@d2,"b2":d2.sum(axis=0),"w1":batch.T@d1,"b1":d1.sum(axis=0)}
                step+=1
                for key in params:
                    gradient=np.clip(gradients[key]+0.001*params[key],-2,2)
                    first[key]=0.9*first[key]+0.1*gradient
                    second[key]=0.999*second[key]+0.001*gradient*gradient
                    params[key]-=0.003*(first[key]/(1-0.9**step))/(np.sqrt(second[key]/(1-0.999**step))+1e-8)
        members.append({key:value.tolist() for key,value in params.items()})
    artifact={"family":"DEEP_ENSEMBLE_V1","architecture":[int(x.shape[1]),16,8,2],"mean":mean.tolist(),"scale":scale.tolist(),"members":members,"member_weights":[1/3]*3,"return_mean":rm,"return_scale":rs,"calibration":[1.0,0.0],"seed":seed,"training_epochs":epochs}
    _,expected=predict(artifact,x)
    artifact["residual_quantiles"]=np.quantile(returns-expected,[0.05,0.95]).tolist()
    return artifact


def calibrate_members(artifact,x,returns):
    logits,predictions=components(artifact,x)
    truth=(returns>0).astype(float)
    errors=np.mean((logistic(logits)-truth)**2,axis=1)
    weights=1/np.maximum(errors,0.05)
    artifact["member_weights"]=(weights/weights.sum()).tolist()
    _,expected=predict(artifact,x)
    # Finite sample calibration quantile; serial dependence remains a limitation.
    errors=np.abs(returns-expected)
    level=min(1,np.ceil((len(errors)+1)*0.9)/len(errors))
    artifact["calibration_return_radius_pct"]=float(np.quantile(errors,level,method="higher"))
    artifact["calibration_samples"]=len(errors)


def uncertainty(artifact,x):
    logits,returns=components(artifact,x)
    weights=np.asarray(artifact["member_weights"])
    probability=logistic(logits)
    mean=weights@probability
    std=np.sqrt(weights@((probability-mean)**2))
    return {"probability_disagreement_std":float(std[0]),"member_probabilities":probability[:,0].tolist(),"member_return_pct":returns[:,0].tolist(),"abstain":bool(std[0]>0.20),"band_status":"CHRONOLOGICAL_CALIBRATION; SERIAL_DEPENDENCE_CAN_BREAK_COVERAGE"}
